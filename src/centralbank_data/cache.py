"""SQLite WAL full-replace observation cache and sanitized FTS5 metadata catalog."""

from __future__ import annotations

import datetime
import json
import os
import re
import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path

from centralbank_data.models import DatasetInfo, DimensionInfo, Observation, SeriesData
from centralbank_data.sqlite_support import (
    begin_schema_build,
    configure_connection,
    discard_if_damaged,
)

CACHE_SCHEMA_VERSION = 1
# Attribute marking a series whose publisher could only supply recent observations.
PARTIAL_HISTORY = "history"
_PARTIAL_TTL_SECONDS = 600
CATALOG_TTL_SECONDS = 7 * 24 * 3600  # 7 days

TTL_BY_FREQUENCY_SECONDS: dict[str, int] = {
    "D": 6 * 3600,
    "B": 6 * 3600,
    "E": 6 * 3600,
    "W": 24 * 3600,
    "M": 72 * 3600,
    "Q": 72 * 3600,
    "H": 72 * 3600,
    "S": 72 * 3600,
    "A": 72 * 3600,
}

_DATASET_SCHEMAS_DDL = """
    CREATE TABLE IF NOT EXISTS dataset_schemas (
        provider TEXT NOT NULL,
        dataset_id TEXT NOT NULL,
        schema_json TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (provider, dataset_id)
    )
"""

_LATEST_SQL = (
    "SELECT period, obs_date, value, status FROM observations "
    "WHERE series_id = ? AND value IS NOT NULL ORDER BY obs_date DESC, period DESC LIMIT 1"
)

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def default_cache_dir() -> Path:
    """Resolve `$CBDATA_CACHE_DIR` or XDG cache directory."""
    env_dir = os.environ.get("CBDATA_CACHE_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg).expanduser() / "centralbank-data"
    return Path.home() / ".cache" / "centralbank-data"


def sanitize_fts_query(raw_query: str) -> str:
    """Convert arbitrary user text into a safe FTS5 MATCH expression (never raises syntax error)."""
    tokens = _FTS_TOKEN_RE.findall(raw_query)
    if not tokens:
        return ""
    # Quote every token so FTS5 operators (NOT, OR, AND, NEAR) and punctuation are literal
    return " ".join(f'"{tok}"*' for tok in tokens[:16])


def ttl_for_frequency(frequency: str) -> int:
    return TTL_BY_FREQUENCY_SECONDS.get(frequency.upper(), 24 * 3600)


def _lifetime(frequency: str, *, partial: bool) -> int:
    """Seconds a copy stays fresh; one that lacks its older history is completed soon."""
    ttl = ttl_for_frequency(frequency)
    return min(ttl, _PARTIAL_TTL_SECONDS) if partial else ttl


_CachedPoints = tuple[
    str, Observation | None, Observation | None, Observation | None, bool, str | None
]


class CacheStore:
    """SQLite WAL store for full-series observations and FTS5 dataset/series catalog."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        clock: Callable[[], datetime.datetime] | None = None,
    ) -> None:
        self._dir = cache_dir if cache_dir is not None else default_cache_dir()
        self._dir.mkdir(parents=True, exist_ok=True)
        self._db_path = self._dir / "store.sqlite"
        self._clock = clock or (lambda: datetime.datetime.now(datetime.UTC))
        self._init_db()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        configure_connection(conn)
        return conn

    def _init_db(self) -> None:
        try:
            conn = self._connect()
        except sqlite3.DatabaseError as exc:
            discard_if_damaged(self._db_path, exc)
            conn = self._connect()
        try:
            ver_row = conn.execute("PRAGMA user_version").fetchone()
            current_ver = int(ver_row[0]) if ver_row else 0
            if current_ver != CACHE_SCHEMA_VERSION:
                self._rebuild_schema(conn)
            # Additive non-destructive upgrades for existing v1 SQLite caches
            conn.execute(_DATASET_SCHEMAS_DDL)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_observations_date_period "
                "ON observations(series_id, obs_date, period)"
            )
            cols = {
                str(r["name"]) for r in conn.execute("PRAGMA table_info(series_meta)").fetchall()
            }
            if "etag_header" not in cols:
                try:
                    conn.execute("ALTER TABLE series_meta ADD COLUMN etag_header TEXT")
                except sqlite3.OperationalError as exc:
                    if "duplicate column" not in str(exc):  # another process added it first
                        raise
        except sqlite3.DatabaseError as exc:
            conn.close()
            discard_if_damaged(self._db_path, exc)
            conn = self._connect()
            self._rebuild_schema(conn)
        finally:
            conn.close()

    def _rebuild_schema(self, conn: sqlite3.Connection) -> None:
        if not begin_schema_build(conn, CACHE_SCHEMA_VERSION):
            return
        try:
            existing_tables = [
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            for tbl in existing_tables:
                conn.execute(f'DROP TABLE IF EXISTS "{tbl}"')
            ddl_statements = [
                _DATASET_SCHEMAS_DDL,
                """
                CREATE TABLE series_meta (
                    series_id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    dataset TEXT NOT NULL,
                    series_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    frequency TEXT NOT NULL,
                    unit TEXT,
                    unit_multiplier INTEGER NOT NULL DEFAULT 0,
                    source_url TEXT NOT NULL,
                    last_updated TEXT,
                    last_modified_header TEXT,
                    etag_header TEXT,
                    fetched_at TEXT NOT NULL,
                    attributes_json TEXT NOT NULL DEFAULT '{}'
                )
                """,
                """
                CREATE TABLE observations (
                    series_id TEXT NOT NULL,
                    period TEXT NOT NULL,
                    obs_date TEXT NOT NULL,
                    value REAL,
                    status TEXT,
                    PRIMARY KEY (series_id, period)
                )
                """,
                "CREATE INDEX idx_observations_date ON observations(series_id, obs_date)",
                "CREATE INDEX idx_observations_date_period ON observations(series_id, obs_date, period)",
                """
                CREATE TABLE catalog_datasets (
                    provider TEXT NOT NULL,
                    dataset_id TEXT NOT NULL,
                    agency_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    version TEXT NOT NULL DEFAULT '',
                    structure_id TEXT NOT NULL DEFAULT '',
                    structure_agency TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (provider, dataset_id)
                )
                """,
                """
                CREATE TABLE catalog_sync (
                    provider TEXT PRIMARY KEY,
                    synced_at TEXT NOT NULL,
                    dataset_count INTEGER NOT NULL
                )
                """,
                """
                CREATE VIRTUAL TABLE catalog_fts USING fts5(
                    kind UNINDEXED,
                    provider UNINDEXED,
                    item_id,
                    dataset,
                    title,
                    description,
                    tokenize='unicode61'
                )
                """,
            ]
            for stmt in ddl_statements:
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version = {CACHE_SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    def get_series(
        self,
        series_id: str,
        *,
        start: datetime.date | None = None,
        end: datetime.date | None = None,
        last_n: int | None = None,
    ) -> tuple[SeriesData, str | None, str | None, bool] | None:
        """Return `(SeriesData, last_modified, etag, is_expired)` or `None` if uncached."""
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            meta = conn.execute(
                "SELECT * FROM series_meta WHERE series_id = ?", (series_id,)
            ).fetchone()
            if meta is None:
                conn.execute("COMMIT")
                return None

            clauses = ["series_id = ?"]
            params: list[object] = [series_id]
            if start is not None:
                clauses.append("obs_date >= ?")
                params.append(start.isoformat())
            if end is not None:
                clauses.append("obs_date <= ?")
                params.append(end.isoformat())
            where_sql = " AND ".join(clauses)

            if last_n is not None:
                if last_n <= 0:
                    rows: list[sqlite3.Row] = []
                else:
                    rows = list(
                        conn.execute(
                            f"SELECT period, obs_date, value, status FROM observations "
                            f"WHERE {where_sql} ORDER BY obs_date DESC, period DESC LIMIT ?",
                            [*params, last_n],
                        ).fetchall()
                    )
                    rows.reverse()
            else:
                rows = list(
                    conn.execute(
                        f"SELECT period, obs_date, value, status FROM observations "
                        f"WHERE {where_sql} ORDER BY obs_date ASC, period ASC",
                        params,
                    ).fetchall()
                )
            latest = conn.execute(_LATEST_SQL, (series_id,)).fetchone()
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        observations = tuple(
            Observation(
                period=str(r["period"]),
                date=datetime.date.fromisoformat(str(r["obs_date"])),
                value=float(r["value"]) if r["value"] is not None else None,
                status=str(r["status"]) if r["status"] is not None else None,
            )
            for r in rows
        )
        attrs = json.loads(str(meta["attributes_json"]))
        series = SeriesData(
            series_id=str(meta["series_id"]),
            provider=str(meta["provider"]),
            dataset=str(meta["dataset"]),
            key=str(meta["series_key"]),
            title=str(meta["title"]),
            frequency=str(meta["frequency"]),
            unit=str(meta["unit"]) if meta["unit"] is not None else None,
            unit_multiplier=int(meta["unit_multiplier"]),
            source_url=str(meta["source_url"]),
            last_updated=str(meta["last_updated"]) if meta["last_updated"] is not None else None,
            fetched_at=str(meta["fetched_at"]),
            observations=observations,
            stale=False,
            attributes=attrs if isinstance(attrs, dict) else {},
            latest_period=str(latest["period"]) if latest is not None else None,
            latest_date=(
                datetime.date.fromisoformat(str(latest["obs_date"])) if latest is not None else None
            ),
            latest_value=float(latest["value"]) if latest is not None else None,
        )
        fetched_dt = datetime.datetime.fromisoformat(series.fetched_at)
        age = (self._clock() - fetched_dt).total_seconds()
        is_expired = age > _lifetime(series.frequency, partial=PARTIAL_HISTORY in series.attributes)
        last_mod = (
            str(meta["last_modified_header"]) if meta["last_modified_header"] is not None else None
        )
        etag = str(meta["etag_header"]) if meta["etag_header"] is not None else None
        return series, last_mod, etag, is_expired

    def get_series_points(
        self,
        series_id: str,
        *,
        as_of: datetime.date,
        compare_to: datetime.date | None = None,
    ) -> _CachedPoints | None:
        """Look up single points for a comparison without reading the series.

        Returns `(fetched_at, latest, as_of, compare_to, is_expired, partial_history)`.
        """
        points = self.get_series_points_many([series_id], as_of=as_of, compare_to=compare_to)
        return points[series_id]

    def get_series_points_many(
        self,
        series_ids: Sequence[str],
        *,
        as_of: datetime.date,
        compare_to: datetime.date | None = None,
    ) -> dict[str, _CachedPoints | None]:
        """Read comparison points in one snapshot, closed before any provider fetch."""
        if not series_ids:
            return {}

        def read(series_id: str) -> _CachedPoints | None:
            meta = conn.execute(
                "SELECT frequency, fetched_at, attributes_json FROM series_meta WHERE series_id = ?",
                (series_id,),
            ).fetchone()
            if meta is None:
                return None

            def _point_at(max_date: datetime.date | None) -> Observation | None:
                if max_date is None:
                    row = conn.execute(_LATEST_SQL, (series_id,)).fetchone()
                else:
                    row = conn.execute(
                        "SELECT period, obs_date, value, status FROM observations "
                        "WHERE series_id = ? AND obs_date <= ? AND value IS NOT NULL "
                        "ORDER BY obs_date DESC, period DESC LIMIT 1",
                        (series_id, max_date.isoformat()),
                    ).fetchone()
                if row is None:
                    return None
                return Observation(
                    period=str(row["period"]),
                    date=datetime.date.fromisoformat(str(row["obs_date"])),
                    value=float(row["value"]),
                    status=str(row["status"]) if row["status"] is not None else None,
                )

            latest_obs = _point_at(None)
            as_of_obs = _point_at(as_of)
            cmp_obs = _point_at(compare_to) if compare_to is not None else None

            fetched_at = str(meta["fetched_at"])
            fetched_dt = datetime.datetime.fromisoformat(fetched_at)
            age = (self._clock() - fetched_dt).total_seconds()
            partial = json.loads(str(meta["attributes_json"])).get(PARTIAL_HISTORY)
            is_expired = age > _lifetime(str(meta["frequency"]), partial=partial is not None)
            return fetched_at, latest_obs, as_of_obs, cmp_obs, is_expired, partial

        conn = self._connect()
        try:
            conn.execute("BEGIN")
            points = {sid: read(sid) for sid in dict.fromkeys(series_ids)}
            conn.execute("COMMIT")
            return points
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def put_series(
        self,
        series: SeriesData,
        *,
        last_modified_header: str | None = None,
        etag_header: str | None = None,
        keep_older: bool = False,
    ) -> None:
        """Atomically replace a full series (metadata + observations) in one transaction.

        `keep_older` is for a response that covers only recent dates: stored observations outside
        its dates stay, unless older ones would leave an unmarked gap before its first date. Deciding that inside the transaction means a full history written
        by another process a moment ago is kept too.
        """
        if keep_older and not series.observations:
            raise ValueError("a partial series without observations must not be stored")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            attributes = dict(series.attributes)
            replaced = ("", "9999")
            if keep_older:
                first, last = (series.observations[i].date.isoformat() for i in (0, -1))
                stored = conn.execute(
                    "SELECT attributes_json FROM series_meta WHERE series_id = ? AND EXISTS "
                    "(SELECT 1 FROM observations WHERE series_id = ? AND obs_date < ?)",
                    (series.series_id, series.series_id, first),
                ).fetchone()
                adjoining = conn.execute(
                    "SELECT 1 FROM observations WHERE series_id = ? AND obs_date >= ? LIMIT 1",
                    (series.series_id, first),
                ).fetchone()
                replaced = (first if adjoining else "", last)
                if (
                    stored is not None
                    and adjoining
                    and PARTIAL_HISTORY not in json.loads(str(stored[0]))
                ):
                    attributes.pop(PARTIAL_HISTORY, None)
            conn.execute(
                """
                INSERT INTO series_meta (
                    series_id, provider, dataset, series_key, title, frequency,
                    unit, unit_multiplier, source_url, last_updated,
                    last_modified_header, etag_header, fetched_at, attributes_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(series_id) DO UPDATE SET
                    title=excluded.title,
                    frequency=excluded.frequency,
                    unit=excluded.unit,
                    unit_multiplier=excluded.unit_multiplier,
                    source_url=excluded.source_url,
                    last_updated=excluded.last_updated,
                    last_modified_header=excluded.last_modified_header,
                    etag_header=excluded.etag_header,
                    fetched_at=excluded.fetched_at,
                    attributes_json=excluded.attributes_json
                """,
                (
                    series.series_id,
                    series.provider,
                    series.dataset,
                    series.key,
                    series.title,
                    series.frequency,
                    series.unit,
                    series.unit_multiplier,
                    series.source_url,
                    series.last_updated,
                    last_modified_header,
                    etag_header,
                    series.fetched_at,
                    json.dumps(attributes, sort_keys=True),
                ),
            )
            conn.execute(
                "DELETE FROM observations WHERE series_id = ? AND obs_date BETWEEN ? AND ?",
                (series.series_id, *replaced),
            )
            conn.executemany(
                "INSERT INTO observations (series_id, period, obs_date, value, status) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (series.series_id, obs.period, obs.date.isoformat(), obs.value, obs.status)
                    for obs in series.observations
                ],
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def touch_series_fetched_at(self, series_id: str, fetched_at: str) -> None:
        """Bump fetched_at on HTTP 304 Not Modified without rewriting observation rows."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE series_meta SET fetched_at = ? WHERE series_id = ?",
                (fetched_at, series_id),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def put_catalog(
        self,
        provider: str,
        datasets: list[DatasetInfo],
    ) -> str:
        """Atomically replace a provider's synced dataset catalog and FTS5 index.

        Curated series are not stored: search reads them from the installed definitions, so an
        upgraded package can never search outdated titles.
        """
        synced_at = self._clock().isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM catalog_datasets WHERE provider = ?", (provider,))
            conn.executemany(
                """
                INSERT INTO catalog_datasets (
                    provider, dataset_id, agency_id, name, version,
                    structure_id, structure_agency, description
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        ds.provider,
                        ds.dataset_id,
                        ds.agency_id,
                        ds.name,
                        ds.version,
                        ds.structure_id,
                        ds.structure_agency,
                        ds.description,
                    )
                    for ds in datasets
                ],
            )
            conn.execute(
                """
                INSERT INTO catalog_sync (provider, synced_at, dataset_count)
                VALUES (?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    synced_at=excluded.synced_at,
                    dataset_count=excluded.dataset_count
                """,
                (provider, synced_at, len(datasets)),
            )
            conn.execute("DELETE FROM catalog_fts WHERE provider = ?", (provider,))
            fts_rows: list[tuple[str, str, str, str, str, str]] = [
                (
                    "dataset",
                    ds.provider,
                    f"{ds.provider}:{ds.dataset_id}",
                    ds.dataset_id,
                    ds.name,
                    ds.description,
                )
                for ds in datasets
            ]
            conn.executemany(
                "INSERT INTO catalog_fts (kind, provider, item_id, dataset, title, description) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                fts_rows,
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return synced_at

    def catalog_sync_info(self, provider: str) -> tuple[int, str | None, bool]:
        """Return `(dataset_count, synced_at, is_expired)` for a provider's catalog."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT dataset_count, synced_at FROM catalog_sync WHERE provider = ?",
                (provider,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return 0, None, True
        synced_at = str(row["synced_at"])
        age = (self._clock() - datetime.datetime.fromisoformat(synced_at)).total_seconds()
        return int(row["dataset_count"]), synced_at, age > CATALOG_TTL_SECONDS

    def get_dataset(self, provider: str, dataset_id: str) -> DatasetInfo | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM catalog_datasets WHERE provider = ? AND dataset_id = ?",
                (provider, dataset_id),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT * FROM catalog_datasets "
                    "WHERE provider = ? AND UPPER(dataset_id) = UPPER(?) LIMIT 1",
                    (provider, dataset_id),
                ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return DatasetInfo(
            provider=str(row["provider"]),
            dataset_id=str(row["dataset_id"]),
            agency_id=str(row["agency_id"]),
            name=str(row["name"]),
            version=str(row["version"]),
            structure_id=str(row["structure_id"]),
            structure_agency=str(row["structure_agency"]),
            description=str(row["description"]),
        )

    def get_dataset_schema(self, provider: str, dataset_id: str) -> list[DimensionInfo] | None:
        """Return cached full unfiltered dimensions if fresh within CATALOG_TTL_SECONDS."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT schema_json, fetched_at FROM dataset_schemas "
                "WHERE provider = ? AND dataset_id = ?",
                (provider, dataset_id),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        age = (
            self._clock() - datetime.datetime.fromisoformat(str(row["fetched_at"]))
        ).total_seconds()
        if age > CATALOG_TTL_SECONDS:
            return None
        raw_dims = json.loads(str(row["schema_json"]))
        return [
            DimensionInfo(
                dimension_id=str(d["dimension_id"]),
                position=int(d["position"]),
                name=str(d["name"]),
                codelist_id=str(d["codelist_id"]),
                codes=tuple((str(c[0]), str(c[1])) for c in d["codes"]),
                total_codes=int(d["total_codes"]),
            )
            for d in raw_dims
        ]

    def put_dataset_schema(
        self,
        provider: str,
        dataset_id: str,
        dimensions: list[DimensionInfo],
    ) -> None:
        """Persist full unfiltered dataset dimensions in SQLite (7-day TTL)."""
        payload = json.dumps(
            [
                {
                    "dimension_id": d.dimension_id,
                    "position": d.position,
                    "name": d.name,
                    "codelist_id": d.codelist_id,
                    "codes": [[c, lbl] for c, lbl in d.codes],
                    "total_codes": d.total_codes,
                }
                for d in dimensions
            ],
            separators=(",", ":"),
        )
        now_iso = self._clock().isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO dataset_schemas (provider, dataset_id, schema_json, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(provider, dataset_id) DO UPDATE SET
                    schema_json = excluded.schema_json,
                    fetched_at = excluded.fetched_at
                """,
                (provider, dataset_id, payload, now_iso),
            )
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def search_datasets(
        self,
        match_expression: str,
        *,
        provider: str | None = None,
        limit: int = 200,
    ) -> list[tuple[DatasetInfo, float]]:
        """Return `(dataset, bm25)` candidates for a prepared FTS5 expression, best first."""
        clauses = ["catalog_fts MATCH ?", "f.kind = 'dataset'"]
        params: list[object] = [match_expression]
        if provider is not None:
            clauses.append("f.provider = ?")
            params.append(provider)
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT f.provider, f.dataset, f.title, f.description, "
                "bm25(catalog_fts) AS rank FROM catalog_fts f "
                f"WHERE {' AND '.join(clauses)} ORDER BY rank LIMIT ?",
                [*params, limit],
            ).fetchall()
        finally:
            conn.close()
        return [
            (
                DatasetInfo(
                    provider=str(r["provider"]),
                    dataset_id=str(r["dataset"]),
                    agency_id="",
                    name=str(r["title"]),
                    description=str(r["description"]),
                ),
                float(r["rank"]),
            )
            for r in rows
        ]
