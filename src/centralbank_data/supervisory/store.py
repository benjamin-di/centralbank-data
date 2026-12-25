"""SQLite WAL store for Tier 1 bank-level supervisory data (`supervisory.sqlite`)."""

from __future__ import annotations

import datetime
import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from centralbank_data.cache import default_cache_dir, sanitize_fts_query
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.sqlite_support import (
    begin_schema_build,
    configure_connection,
    discard_if_damaged,
    is_locked,
)
from centralbank_data.supervisory.manifest import load_supervisory_units
from centralbank_data.supervisory.models import (
    BankFactsResult,
    BankHit,
    BreakdownPreset,
    ExerciseStatus,
    MetricDataset,
    MetricInfo,
    SortBy,
    SupervisoryDataset,
    SupervisoryManifest,
    SupervisoryStatus,
)
from centralbank_data.supervisory.queries import (
    query_credit_breakdown,
    query_eba_st,
    query_sovereign_by_country,
    query_ssm_st,
    query_st_credit_by_stage,
    query_transparency,
)

SUPERVISORY_SCHEMA_VERSION = 2
AGGREGATE_LEI = "XXXXXXXXXXXXXXXXXXXX"

_BREAKDOWN_REQUIRED_KINDS: dict[str, tuple[str, ...]] = {
    "sovereign_by_country": ("tr_sov",),
    "credit_by_exposure": ("tr_cre",),
    "npe_by_status": ("tr_cre",),
    "nace": ("tr_cre",),
    "st_credit_by_stage": ("tra_cre_irb", "tra_cre_sta"),
}

_TIER2_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS transparency_sovereign_facts (
        exercise TEXT NOT NULL,
        bank_id INTEGER NOT NULL,
        period INTEGER NOT NULL,
        item_code TEXT NOT NULL,
        country_code INTEGER NOT NULL,
        maturity INTEGER NOT NULL,
        accounting_portfolio INTEGER NOT NULL,
        amount REAL,
        PRIMARY KEY (
            exercise, bank_id, period, item_code,
            country_code, maturity, accounting_portfolio
        )
    ) WITHOUT ROWID
    """,
    "CREATE INDEX IF NOT EXISTS idx_tsov_bank ON transparency_sovereign_facts(bank_id, exercise, period)",
    "CREATE INDEX IF NOT EXISTS idx_tsov_ex_country ON transparency_sovereign_facts(exercise, country_code, maturity, period)",
    """
    CREATE TABLE IF NOT EXISTS transparency_credit_facts (
        exercise TEXT NOT NULL,
        bank_id INTEGER NOT NULL,
        period INTEGER NOT NULL,
        item_code TEXT NOT NULL,
        portfolio INTEGER NOT NULL,
        country_code INTEGER NOT NULL,
        exposure INTEGER NOT NULL,
        status INTEGER NOT NULL,
        perf_status INTEGER NOT NULL,
        nace_code INTEGER NOT NULL,
        country_rank INTEGER NOT NULL,
        amount REAL,
        PRIMARY KEY (
            exercise, bank_id, period, item_code,
            portfolio, country_code, exposure, status, perf_status, nace_code
        )
    ) WITHOUT ROWID
    """,
    "CREATE INDEX IF NOT EXISTS idx_tcre_bank ON transparency_credit_facts(bank_id, exercise, period)",
    """
    CREATE TABLE IF NOT EXISTS eba_stress_credit_facts (
        exercise TEXT NOT NULL,
        bank_id INTEGER NOT NULL,
        period INTEGER NOT NULL,
        item_code TEXT NOT NULL,
        approach TEXT NOT NULL,
        scenario TEXT NOT NULL,
        portfolio INTEGER NOT NULL,
        ifrs9_stage INTEGER NOT NULL,
        exposure INTEGER NOT NULL,
        country_code INTEGER NOT NULL,
        perf_status INTEGER NOT NULL,
        country_rank INTEGER NOT NULL,
        amount REAL,
        PRIMARY KEY (
            exercise, bank_id, period, item_code, approach, scenario,
            portfolio, ifrs9_stage, exposure, country_code, perf_status
        )
    ) WITHOUT ROWID
    """,
    "CREATE INDEX IF NOT EXISTS idx_stcre_bank ON eba_stress_credit_facts(bank_id, exercise, period)",
]

_NORM_SPACE_RE = re.compile(r"[^a-z0-9]+")


def normalize_bank_name(name: str) -> str:
    """Normalize bank name for deterministic matching (ASCII fold, lower, collapsed spaces)."""
    cleaned = name.replace("\u200b", "").replace("\u00a0", " ")
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _NORM_SPACE_RE.sub(" ", ascii_only.lower()).strip()


_LEGAL_FORM_RE = re.compile(
    r"(?: (?:aktiengesellschaft|societe anonyme|societa per azioni|ag|eg|se|plc|ltd|limited"
    r"|gmbh|oyj|abp|asa|ab|s a r l|sarl|s p a|spa|s a|sa|n v|nv|a s))+$"
)


def strip_legal_form(norm_name: str) -> str:
    """Drop a trailing legal form: EBA prints 'Aktiengesellschaft' where people type 'AG'."""
    return _LEGAL_FORM_RE.sub("", norm_name)


def _init_schema_on_conn(conn: sqlite3.Connection) -> None:
    """Create all supervisory tables and FTS5 indexes on a fresh connection."""
    ddl_statements = [
        """
        CREATE TABLE synced_releases (
            exercise TEXT NOT NULL,
            dataset_kind TEXT NOT NULL,
            url TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            row_count INTEGER NOT NULL,
            synced_at TEXT NOT NULL,
            PRIMARY KEY (exercise, dataset_kind)
        )
        """,
        """
        CREATE TABLE institutions (
            bank_id INTEGER PRIMARY KEY,
            canonical_lei TEXT UNIQUE,
            name TEXT NOT NULL,
            norm_name TEXT NOT NULL,
            country TEXT NOT NULL,
            nsa TEXT,
            kind TEXT NOT NULL DEFAULT 'bank'
        )
        """,
        "CREATE INDEX idx_institutions_country ON institutions(country)",
        "CREATE INDEX idx_institutions_norm_name ON institutions(norm_name)",
        """
        CREATE VIRTUAL TABLE institutions_fts USING fts5(
            bank_id UNINDEXED,
            name,
            norm_name,
            canonical_lei,
            country,
            tokenize='unicode61'
        )
        """,
        """
        CREATE TABLE institution_leis (
            lei TEXT NOT NULL,
            exercise TEXT NOT NULL,
            bank_id INTEGER NOT NULL,
            PRIMARY KEY (lei, exercise)
        )
        """,
        "CREATE INDEX idx_institution_leis_lei ON institution_leis(lei)",
        "CREATE INDEX idx_institution_leis_bank_id ON institution_leis(bank_id)",
        """
        CREATE TABLE dim_codes (
            exercise_family TEXT NOT NULL,
            dimension TEXT NOT NULL,
            code TEXT NOT NULL,
            label TEXT NOT NULL,
            iso_code TEXT,
            PRIMARY KEY (exercise_family, dimension, code)
        )
        """,
        """
        CREATE TABLE metrics (
            dataset TEXT NOT NULL,
            exercise TEXT NOT NULL,
            item_code TEXT NOT NULL,
            template TEXT NOT NULL,
            category TEXT NOT NULL,
            label TEXT NOT NULL,
            unit TEXT NOT NULL,
            prev_items_json TEXT NOT NULL,
            PRIMARY KEY (dataset, exercise, item_code)
        )
        """,
        """
        CREATE VIRTUAL TABLE metrics_fts USING fts5(
            dataset UNINDEXED,
            exercise UNINDEXED,
            item_code,
            template,
            category,
            label,
            tokenize='unicode61'
        )
        """,
        """
        CREATE TABLE item_slices (
            dataset TEXT NOT NULL,
            exercise TEXT NOT NULL,
            item_code TEXT NOT NULL,
            default_dims_json TEXT NOT NULL,
            PRIMARY KEY (dataset, exercise, item_code)
        )
        """,
        """
        CREATE TABLE transparency_facts (
            exercise TEXT NOT NULL,
            domain TEXT NOT NULL,
            bank_id INTEGER NOT NULL,
            period INTEGER NOT NULL,
            item_code TEXT NOT NULL,
            assets_fv INTEGER NOT NULL,
            assets_stages INTEGER NOT NULL,
            exposure INTEGER NOT NULL,
            fin_inst INTEGER NOT NULL,
            portfolio INTEGER NOT NULL,
            mkt_modprod INTEGER NOT NULL,
            mkt_risk INTEGER NOT NULL,
            amount REAL,
            n_quarters INTEGER,
            fin_year_end INTEGER,
            is_default_slice INTEGER NOT NULL,
            PRIMARY KEY (
                exercise, domain, bank_id, period, item_code,
                assets_fv, assets_stages, exposure, fin_inst,
                portfolio, mkt_modprod, mkt_risk
            )
        ) WITHOUT ROWID
        """,
        "CREATE INDEX idx_tf_bank_item ON transparency_facts(bank_id, item_code, exercise, period)",
        "CREATE INDEX idx_tf_exercise_item ON transparency_facts(exercise, item_code, is_default_slice)",
        """
        CREATE TABLE eba_stress_test_facts (
            exercise TEXT NOT NULL,
            bank_id INTEGER NOT NULL,
            period INTEGER NOT NULL,
            item_code TEXT NOT NULL,
            scenario TEXT NOT NULL,
            value_num REAL,
            value_text TEXT,
            PRIMARY KEY (exercise, bank_id, period, item_code, scenario)
        ) WITHOUT ROWID
        """,
        "CREATE INDEX idx_st_bank_item ON eba_stress_test_facts(bank_id, item_code, exercise)",
        """
        CREATE TABLE ssm_stress_test (
            exercise TEXT NOT NULL,
            bank_key TEXT NOT NULL,
            bank_name TEXT NOT NULL,
            bank_id INTEGER,
            sample TEXT,
            max_cet1_depletion_fl TEXT,
            min_cet1_fl TEXT,
            min_lr_fl TEXT,
            max_cet1_depletion_tr TEXT,
            min_cet1_tr TEXT,
            min_lr_tr TEXT,
            cet1_ratio_start REAL,
            crr3_effect_fl REAL,
            crr3_effect_tr REAL,
            cet1_capital_eur_mn REAL,
            lr_start REAL,
            nii_eur_mn REAL,
            llp_eur_mn REAL,
            pnl_eur_mn REAL,
            delta_nii_pp REAL,
            delta_llp_pp REAL,
            delta_pnl_pp REAL,
            llp_delta_sign TEXT NOT NULL,
            PRIMARY KEY (exercise, bank_key)
        )
        """,
        "CREATE INDEX idx_ssm_bank_id ON ssm_stress_test(bank_id)",
        *_TIER2_DDL,
    ]
    if not begin_schema_build(conn, SUPERVISORY_SCHEMA_VERSION):
        return
    try:
        existing = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for tbl in existing:
            conn.execute(f'DROP TABLE IF EXISTS "{tbl}"')
        for stmt in ddl_statements:
            conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {SUPERVISORY_SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _resolve_unit(item_code: str, template: str) -> str:
    """Resolve a unit from the installed map, not from the copy stored at ingest time.

    Releases are only re-ingested when EBA's files change, so a stored unit would outlive a
    correction to the map.
    """
    return load_supervisory_units().resolve(item_code, template=template)


# Everyday abbreviations -> the wording EBA uses in item labels.
_METRIC_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"\b{abbr}\b", re.IGNORECASE), full)
    for abbr, full in (
        ("cet ?1", "common equity tier 1"),
        ("at1", "additional tier 1"),
        ("t2", "tier 2"),
        ("nii", "net interest income"),
        ("rwas?", "risk exposure amount"),
        ("trea", "total risk exposure amount"),
        ("npls?", "non-performing"),
        ("npes?", "non-performing exposures"),
        ("p2r", "pillar 2 requirement"),
        ("net profit", "profit or loss for the year"),
    )
)


def metric_match_expression(query: str) -> str:
    """Build an FTS expression matching the words as typed or in EBA's official wording."""
    official = query
    for pattern, full in _METRIC_ALIASES:
        official = pattern.sub(full, official)
    typed = sanitize_fts_query(query)
    if official == query or not typed:
        return typed
    return f"({typed}) OR ({sanitize_fts_query(official)})"


def _connect_sqlite(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    configure_connection(conn)
    return conn


def rebuild_institutions_fts(conn: sqlite3.Connection) -> None:
    """Rebuild institutions_fts from the institutions table."""
    conn.execute("DELETE FROM institutions_fts")
    conn.execute(
        """
        INSERT INTO institutions_fts (bank_id, name, norm_name, canonical_lei, country)
        SELECT bank_id, name, norm_name, COALESCE(canonical_lei, ''), country
        FROM institutions
        """
    )


def rebuild_metrics_fts(conn: sqlite3.Connection) -> None:
    """Rebuild metrics_fts from the metrics table."""
    conn.execute("DELETE FROM metrics_fts")
    conn.execute(
        """
        INSERT INTO metrics_fts (dataset, exercise, item_code, template, category, label)
        SELECT dataset, exercise, item_code, template, category, label
        FROM metrics
        """
    )


def _merge_bank_ids(conn: sqlite3.Connection, keep_id: int, drop_id: int) -> None:
    """Merge drop_id into keep_id across all fact and bridge tables."""
    if keep_id == drop_id:
        return
    conn.execute(
        "UPDATE OR REPLACE institution_leis SET bank_id = ? WHERE bank_id = ?",
        (keep_id, drop_id),
    )
    conn.execute(
        "UPDATE OR REPLACE transparency_facts SET bank_id = ? WHERE bank_id = ?",
        (keep_id, drop_id),
    )
    conn.execute(
        "UPDATE OR REPLACE eba_stress_test_facts SET bank_id = ? WHERE bank_id = ?",
        (keep_id, drop_id),
    )
    conn.execute(
        "UPDATE OR REPLACE transparency_sovereign_facts SET bank_id = ? WHERE bank_id = ?",
        (keep_id, drop_id),
    )
    conn.execute(
        "UPDATE OR REPLACE transparency_credit_facts SET bank_id = ? WHERE bank_id = ?",
        (keep_id, drop_id),
    )
    conn.execute(
        "UPDATE OR REPLACE eba_stress_credit_facts SET bank_id = ? WHERE bank_id = ?",
        (keep_id, drop_id),
    )
    conn.execute(
        "UPDATE ssm_stress_test SET bank_id = ? WHERE bank_id = ?",
        (keep_id, drop_id),
    )
    conn.execute("DELETE FROM institutions WHERE bank_id = ?", (drop_id,))


def upsert_institution(
    conn: sqlite3.Connection,
    *,
    lei: str,
    exercise: str,
    name: str,
    country: str,
    nsa: str | None = None,
    historical_leis: dict[str, str] | None = None,
) -> int:
    """Upsert an institution and bridge any historical LEIs to a single canonical bank_id."""
    lei_clean = lei.strip().upper()
    name_clean = name.strip() or lei_clean
    norm = normalize_bank_name(name_clean)
    country_clean = country.strip().upper() or "EU"
    kind = "aggregate" if lei_clean == AGGREGATE_LEI else "bank"

    # 1. Check if this LEI is already known directly or via institution_leis
    row = conn.execute(
        "SELECT bank_id, canonical_lei, name FROM institutions WHERE canonical_lei = ?",
        (lei_clean,),
    ).fetchone()
    if row is None:
        bridge = conn.execute(
            "SELECT bank_id FROM institution_leis WHERE lei = ? LIMIT 1",
            (lei_clean,),
        ).fetchone()
        if bridge is not None:
            row = conn.execute(
                "SELECT bank_id, canonical_lei, name FROM institutions WHERE bank_id = ?",
                (int(bridge["bank_id"]),),
            ).fetchone()

    # 2. Check if any historical LEI already exists
    hist_bank_ids: list[int] = []
    if historical_leis:
        for hist_lei in historical_leis.values():
            h_clean = hist_lei.strip().upper()
            if not h_clean or h_clean == lei_clean:
                continue
            h_row = conn.execute(
                "SELECT bank_id FROM institutions WHERE canonical_lei = ?",
                (h_clean,),
            ).fetchone()
            if h_row is not None:
                hist_bank_ids.append(int(h_row["bank_id"]))
            hb = conn.execute(
                "SELECT bank_id FROM institution_leis WHERE lei = ? LIMIT 1",
                (h_clean,),
            ).fetchone()
            if hb is not None:
                hist_bank_ids.append(int(hb["bank_id"]))

    if row is not None:
        bank_id = int(row["bank_id"])
        existing_lei = str(row["canonical_lei"] or "")
        existing_name = str(row["name"] or "")
        # Update name/country/nsa when we have richer metadata for the canonical LEI
        # (do not let a historical LEI overwrite an already-populated canonical bank name)
        if name_clean != lei_clean and (lei_clean == existing_lei or existing_name == existing_lei):
            conn.execute(
                """
                UPDATE institutions
                SET name = ?, norm_name = ?, country = ?, nsa = COALESCE(?, nsa), kind = ?
                WHERE bank_id = ?
                """,
                (name_clean, norm, country_clean, nsa, kind, bank_id),
            )
    elif hist_bank_ids:
        # Promote existing historical institution to the newer canonical_lei
        bank_id = hist_bank_ids[0]
        conn.execute(
            """
            UPDATE institutions
            SET canonical_lei = ?, name = ?, norm_name = ?, country = ?,
                nsa = COALESCE(?, nsa), kind = ?
            WHERE bank_id = ?
            """,
            (lei_clean, name_clean, norm, country_clean, nsa, kind, bank_id),
        )
    else:
        cur = conn.execute(
            """
            INSERT INTO institutions (canonical_lei, name, norm_name, country, nsa, kind)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (lei_clean, name_clean, norm, country_clean, nsa, kind),
        )
        assert cur.lastrowid is not None
        bank_id = int(cur.lastrowid)

    # Merge any other duplicate bank_ids discovered via historical LEIs
    for other_id in dict.fromkeys(hist_bank_ids):
        if other_id != bank_id:
            _merge_bank_ids(conn, bank_id, other_id)

    # Record current and historical LEIs in institution_leis
    conn.execute(
        """
        INSERT INTO institution_leis (lei, exercise, bank_id)
        VALUES (?, ?, ?)
        ON CONFLICT(lei, exercise) DO UPDATE SET bank_id = excluded.bank_id
        """,
        (lei_clean, exercise, bank_id),
    )
    if historical_leis:
        for hist_ex, hist_lei in historical_leis.items():
            h_clean = hist_lei.strip().upper()
            if not h_clean:
                continue
            conn.execute(
                """
                INSERT INTO institution_leis (lei, exercise, bank_id)
                VALUES (?, ?, ?)
                ON CONFLICT(lei, exercise) DO UPDATE SET bank_id = excluded.bank_id
                """,
                (h_clean, hist_ex, bank_id),
            )

    return bank_id


class SupervisoryStore:
    """SQLite WAL store for supervisory.sqlite with atomic staging inside $CBDATA_CACHE_DIR."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        clock: Callable[[], datetime.datetime] | None = None,
    ) -> None:
        self._dir = cache_dir if cache_dir is not None else default_cache_dir()
        self._dir.mkdir(parents=True, exist_ok=True)
        self._db_path = self._dir / "supervisory.sqlite"
        self._clock = clock or (lambda: datetime.datetime.now(datetime.UTC))
        self._ensure_initialized()

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def downloads_dir(self) -> Path:
        return self._dir / ".downloads"

    def _ensure_initialized(self) -> None:
        try:
            conn = _connect_sqlite(self._db_path)
        except sqlite3.DatabaseError as exc:
            discard_if_damaged(self._db_path, exc)
            conn = _connect_sqlite(self._db_path)
        try:
            ver_row = conn.execute("PRAGMA user_version").fetchone()
            current_ver = int(ver_row[0]) if ver_row else 0
            if current_ver == 1:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for stmt in _TIER2_DDL:
                        conn.execute(stmt)
                    conn.execute(f"PRAGMA user_version = {SUPERVISORY_SCHEMA_VERSION}")
                    conn.execute("COMMIT")
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            elif current_ver != SUPERVISORY_SCHEMA_VERSION:
                _init_schema_on_conn(conn)

            # Populate sqlite_stat1 on startup for already-synced stores missing statistics
            has_stat1 = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_stat1'"
            ).fetchone()
            if (
                has_stat1 is None
                or conn.execute("SELECT 1 FROM sqlite_stat1 LIMIT 1").fetchone() is None
            ) and conn.execute("SELECT 1 FROM synced_releases LIMIT 1").fetchone() is not None:
                try:
                    conn.execute("ANALYZE")
                except sqlite3.OperationalError as exc:
                    if not is_locked(exc):  # statistics only affect speed; a sync refreshes them
                        raise
        except sqlite3.DatabaseError as exc:
            conn.close()
            discard_if_damaged(self._db_path, exc)
            conn = _connect_sqlite(self._db_path)
            _init_schema_on_conn(conn)
        finally:
            conn.close()

    def cleanup_stale_downloads(self) -> int:
        """Remove any leftover partial download files from a prior interrupted sync."""
        removed = 0
        dl_dir = self._dir / ".downloads"
        if dl_dir.exists():
            for p in dl_dir.iterdir():
                if p.is_file():
                    p.unlink(missing_ok=True)
                    removed += 1
        legacy_staging = self._dir / "supervisory.sqlite.staging"
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{legacy_staging}{suffix}")
            if p.exists():
                p.unlink(missing_ok=True)
                removed += 1
        return removed

    @contextmanager
    def atomic_staging(self) -> Iterator[sqlite3.Connection]:
        """Yield a WAL-mode write transaction directly on supervisory.sqlite.

        Uses SQLite WAL snapshot isolation (BEGIN IMMEDIATE ... COMMIT) so concurrent
        MCP readers never see half-loaded state or suffer inode-swap WAL races, and
        checkpoints the WAL cleanly after commit.
        """
        self._dir.mkdir(parents=True, exist_ok=True)
        conn = _connect_sqlite(self._db_path)
        conn.execute("BEGIN IMMEDIATE")
        committed = False
        try:
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT")
            committed = True
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            if committed:
                try:
                    conn.execute("ANALYZE")
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.DatabaseError:
                    pass
            conn.close()

    def synced_digests(self, exercise: str) -> dict[str, str]:
        """Return `{dataset_kind: sha256}` for already-synced files of an exercise."""
        conn = _connect_sqlite(self._db_path)
        try:
            rows = conn.execute(
                "SELECT dataset_kind, sha256 FROM synced_releases WHERE exercise = ?",
                (exercise,),
            ).fetchall()
            return {str(r["dataset_kind"]): str(r["sha256"]) for r in rows}
        finally:
            conn.close()

    def status(self, manifest: SupervisoryManifest) -> SupervisoryStatus:
        """Compare manifest exercises against locally synced exercises, file kinds, and row counts."""
        conn = _connect_sqlite(self._db_path)
        try:
            rel_rows = conn.execute(
                """
                SELECT exercise, SUM(row_count) AS total_rows, MAX(synced_at) AS last_synced
                FROM synced_releases
                GROUP BY exercise
                """
            ).fetchall()
            kind_rows = conn.execute(
                "SELECT exercise, dataset_kind FROM synced_releases ORDER BY exercise, dataset_kind"
            ).fetchall()
        finally:
            conn.close()

        by_ex: dict[str, tuple[int, str]] = {
            str(r["exercise"]): (int(r["total_rows"] or 0), str(r["last_synced"])) for r in rel_rows
        }
        kinds_by_ex: dict[str, list[str]] = {}
        for r in kind_rows:
            kinds_by_ex.setdefault(str(r["exercise"]), []).append(str(r["dataset_kind"]))

        statuses: list[ExerciseStatus] = []
        synced_names: list[str] = []
        for ex_name, spec in manifest.exercises.items():
            tier2_set = {f.kind for f in spec.files if f.tier == 2}
            synced_kinds = tuple(kinds_by_ex.get(ex_name, ()))
            tier2_synced = tuple(k for k in synced_kinds if k in tier2_set)
            if ex_name in by_ex:
                rc, sat = by_ex[ex_name]
                synced_names.append(ex_name)
                statuses.append(
                    ExerciseStatus(
                        exercise=ex_name,
                        dataset=spec.dataset,
                        synced=True,
                        row_count=rc,
                        synced_at=sat,
                        synced_kinds=synced_kinds,
                        tier2_synced_kinds=tier2_synced,
                    )
                )
            else:
                statuses.append(
                    ExerciseStatus(
                        exercise=ex_name,
                        dataset=spec.dataset,
                        synced=False,
                        row_count=0,
                        synced_at=None,
                        synced_kinds=(),
                        tier2_synced_kinds=(),
                    )
                )
        db_size_mb = (
            round(self._db_path.stat().st_size / (1024 * 1024), 2)
            if self._db_path.exists()
            else 0.0
        )
        return SupervisoryStatus(
            db_path=str(self._db_path),
            manifest_exercises=tuple(manifest.exercises.keys()),
            synced_exercises=tuple(synced_names),
            exercises=tuple(statuses),
            db_size_mb=db_size_mb,
        )

    def _historical_leis_map(
        self, conn: sqlite3.Connection, bank_ids: Sequence[int]
    ) -> dict[int, tuple[str, ...]]:
        if not bank_ids:
            return {}
        placeholders = ",".join("?" for _ in bank_ids)
        rows = conn.execute(
            f"SELECT bank_id, lei FROM institution_leis WHERE bank_id IN ({placeholders}) "
            f"ORDER BY exercise DESC, lei ASC",
            list(bank_ids),
        ).fetchall()
        grouped: dict[int, list[str]] = {}
        for r in rows:
            bid = int(r["bank_id"])
            lei = str(r["lei"])
            lst = grouped.setdefault(bid, [])
            if lei not in lst:
                lst.append(lei)
        return {bid: tuple(leis) for bid, leis in grouped.items()}

    def search_banks(
        self,
        query: str,
        *,
        country: str | None = None,
        include_aggregates: bool = False,
        limit: int = 20,
    ) -> list[BankHit]:
        """Search institutions by exact LEI (including historical LEIs), norm_name, or FTS5."""
        if not isinstance(query, str) or not query.strip():
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "query must be a non-empty string.")
        if limit < 1 or limit > 100:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "limit must be between 1 and 100.")

        q_clean = query.strip()
        q_upper = q_clean.upper()
        country_clean = country.strip().upper() if country else None

        conn = _connect_sqlite(self._db_path)
        try:
            seen: list[int] = []
            rows_by_id: dict[int, sqlite3.Row] = {}

            def _add_rows(rows: Sequence[sqlite3.Row]) -> None:
                for r in rows:
                    bid = int(r["bank_id"])
                    if bid in rows_by_id:
                        continue
                    if not include_aggregates and str(r["kind"]) == "aggregate":
                        continue
                    if country_clean and str(r["country"]).upper() != country_clean:
                        continue
                    rows_by_id[bid] = r
                    seen.append(bid)

            # 1. Exact canonical LEI or historical LEI match
            direct = conn.execute(
                "SELECT * FROM institutions WHERE UPPER(canonical_lei) = ?",
                (q_upper,),
            ).fetchall()
            _add_rows(direct)

            bridged = conn.execute(
                """
                SELECT i.* FROM institutions i
                JOIN institution_leis il ON il.bank_id = i.bank_id
                WHERE UPPER(il.lei) = ?
                """,
                (q_upper,),
            ).fetchall()
            _add_rows(bridged)

            # 2. Names containing the typed name, with or without its legal form. This comes before
            # word search, where "Deutsche Bank AG" also matches "DZ Bank AG Deutsche ...".
            norm_q = normalize_bank_name(q_clean)
            for name in dict.fromkeys((norm_q, strip_legal_form(norm_q))) if norm_q else ():
                _add_rows(
                    conn.execute(
                        "SELECT * FROM institutions WHERE norm_name LIKE ? "
                        "ORDER BY LENGTH(name), name LIMIT ?",
                        (f"%{name}%", limit * 2),
                    ).fetchall()
                )

            # 3. Same words in any order
            safe_q = sanitize_fts_query(q_clean)
            if safe_q and len(seen) < limit:
                fts_rows = conn.execute(
                    """
                    SELECT i.* FROM institutions_fts f
                    JOIN institutions i ON i.bank_id = f.bank_id
                    WHERE institutions_fts MATCH ?
                    ORDER BY bm25(institutions_fts)
                    LIMIT ?
                    """,
                    (safe_q, limit * 2),
                ).fetchall()
                _add_rows(fts_rows)

            selected_ids = seen[:limit]
            hist_map = self._historical_leis_map(conn, selected_ids)
            return [
                BankHit(
                    bank_id=bid,
                    canonical_lei=str(rows_by_id[bid]["canonical_lei"] or ""),
                    name=str(rows_by_id[bid]["name"]),
                    country=str(rows_by_id[bid]["country"]),
                    nsa=(
                        str(rows_by_id[bid]["nsa"]) if rows_by_id[bid]["nsa"] is not None else None
                    ),
                    kind=str(rows_by_id[bid]["kind"]),
                    historical_leis=tuple(
                        h
                        for h in hist_map.get(bid, ())
                        if h != str(rows_by_id[bid]["canonical_lei"] or "")
                    ),
                )
                for bid in selected_ids
            ]
        finally:
            conn.close()

    def list_metrics(
        self,
        dataset: MetricDataset,
        *,
        exercise: str | None = None,
        query: str | None = None,
        template: str | None = None,
        limit: int = 25,
    ) -> list[MetricInfo]:
        """Search or list supervisory metrics for transparency or eba_stress_test."""
        if dataset not in ("transparency", "eba_stress_test"):
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid metrics dataset {dataset!r}; expected 'transparency' or 'eba_stress_test'.",
            )
        if limit < 1 or limit > 200:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "limit must be between 1 and 200.")

        conn = _connect_sqlite(self._db_path)
        try:
            clauses = ["m.dataset = ?"]
            params: list[Any] = [dataset]
            if exercise:
                clauses.append("m.exercise = ?")
                params.append(exercise.strip().upper())
            if template:
                clauses.append("LOWER(m.template) LIKE ?")
                params.append(f"%{template.strip().lower()}%")

            if query and query.strip():
                q_clean = query.strip()
                # Exact item_code bypass first
                exact_rows = conn.execute(
                    f"SELECT m.* FROM metrics m WHERE {' AND '.join(clauses)} AND m.item_code = ? "
                    f"ORDER BY m.exercise DESC, m.item_code ASC LIMIT ?",
                    [*params, q_clean, limit],
                ).fetchall()
                if exact_rows:
                    rows = exact_rows
                else:
                    safe_q = metric_match_expression(q_clean)
                    if safe_q:
                        rows = conn.execute(
                            f"""
                            SELECT m.* FROM metrics_fts f
                            JOIN metrics m
                              ON m.dataset = f.dataset
                             AND m.exercise = f.exercise
                             AND m.item_code = f.item_code
                            WHERE {" AND ".join(clauses)} AND metrics_fts MATCH ?
                            ORDER BY bm25(metrics_fts), m.exercise DESC
                            LIMIT ?
                            """,
                            [*params, safe_q, limit],
                        ).fetchall()
                    else:
                        rows = []
            else:
                rows = conn.execute(
                    f"SELECT m.* FROM metrics m WHERE {' AND '.join(clauses)} "
                    f"ORDER BY m.exercise DESC, m.item_code ASC LIMIT ?",
                    [*params, limit],
                ).fetchall()

            return [
                MetricInfo(
                    dataset=dataset,
                    exercise=str(r["exercise"]),
                    item_code=str(r["item_code"]),
                    template=str(r["template"]),
                    category=str(r["category"]),
                    label=str(r["label"]),
                    unit=_resolve_unit(str(r["item_code"]), str(r["template"])),
                    prev_items=tuple(json.loads(str(r["prev_items_json"] or "[]"))),
                )
                for r in rows
            ]
        finally:
            conn.close()

    def _resolve_bank_ids(
        self, conn: sqlite3.Connection, bank_refs: Sequence[str]
    ) -> tuple[list[int], bool]:
        """Resolve bank names/LEIs/historical LEIs to bank_ids. Returns `(ids, explicit_agg)`."""
        ids: list[int] = []
        explicit_agg = False
        for raw in bank_refs:
            ref = raw.strip()
            if not ref:
                continue
            ref_upper = ref.upper()
            if ref_upper == AGGREGATE_LEI:
                explicit_agg = True

            # 1. Canonical LEI
            r = conn.execute(
                "SELECT bank_id, kind FROM institutions WHERE UPPER(canonical_lei) = ?",
                (ref_upper,),
            ).fetchone()
            if r is not None:
                bid = int(r["bank_id"])
                if bid not in ids:
                    ids.append(bid)
                if str(r["kind"]) == "aggregate":
                    explicit_agg = True
                continue

            # 2. Historical LEI bridge
            b = conn.execute(
                "SELECT bank_id FROM institution_leis WHERE UPPER(lei) = ? LIMIT 1",
                (ref_upper,),
            ).fetchone()
            if b is not None:
                bid = int(b["bank_id"])
                if bid not in ids:
                    ids.append(bid)
                continue

            # 3. Normalized bank name exact or substring
            norm = normalize_bank_name(ref)
            for name in dict.fromkeys((norm, strip_legal_form(norm))) if norm else ():
                matches = conn.execute(
                    "SELECT bank_id FROM institutions WHERE norm_name = ? OR norm_name LIKE ? LIMIT 10",
                    (name, f"%{name}%"),
                ).fetchall()
                for m in matches:
                    bid = int(m["bank_id"])
                    if bid not in ids:
                        ids.append(bid)
                if matches:
                    break
        return ids, explicit_agg

    def _require_known_references(
        self,
        conn: sqlite3.Connection,
        dataset: SupervisoryDataset,
        banks: Sequence[str] | None,
        metrics: Sequence[str] | None,
    ) -> None:
        """Reject a bank or metric that matches nothing instead of returning an empty success."""
        if dataset == "ssm_stress_test":
            return  # SSM rows also match on the bank's printed name and have no item codes
        for bank in banks or ():
            if bank.strip() and not self._resolve_bank_ids(conn, [bank])[0]:
                raise CentralBankError(
                    ErrorCode.NOT_FOUND,
                    f"No bank matches {bank!r}. Find the name or LEI with cb_search_banks.",
                )
        for metric in metrics or ():
            code = metric.strip()
            known = conn.execute(
                "SELECT 1 FROM metrics WHERE dataset = ? AND item_code = ? LIMIT 1",
                (dataset, code),
            ).fetchone()
            if not code or known is not None:
                continue
            similar = "; ".join(
                f"{m.item_code} = {m.label[:60]}"
                for m in self.list_metrics(dataset, query=code, limit=3)
            )
            hint = f" Similar items: {similar}." if similar else ""
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"{metric!r} is not an item code in {dataset}.{hint} "
                "Find codes with cb_list_bank_metrics.",
            )

    def _is_dataset_synced(
        self,
        conn: sqlite3.Connection,
        dataset: SupervisoryDataset,
        exercise: str | None,
        manifest: SupervisoryManifest,
    ) -> tuple[bool, list[str]]:
        """Check whether requested exercise (or any exercise for dataset) is synced."""
        valid_exercises = [ex for ex, spec in manifest.exercises.items() if spec.dataset == dataset]
        if exercise is not None:
            ex_norm = exercise.strip().upper()
            if ex_norm not in manifest.exercises:
                raise CentralBankError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Unknown exercise {exercise!r}. Available: {sorted(manifest.exercises.keys())}",
                )
            if manifest.exercises[ex_norm].dataset != dataset:
                raise CentralBankError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Exercise {ex_norm!r} belongs to dataset "
                    f"{manifest.exercises[ex_norm].dataset!r}, not {dataset!r}.",
                )
            row = conn.execute(
                "SELECT 1 FROM synced_releases WHERE exercise = ? LIMIT 1",
                (ex_norm,),
            ).fetchone()
            return (row is not None), [ex_norm]

        if not valid_exercises:
            return False, []
        placeholders = ",".join("?" for _ in valid_exercises)
        rows = conn.execute(
            f"SELECT DISTINCT exercise FROM synced_releases WHERE exercise IN ({placeholders})",
            valid_exercises,
        ).fetchall()
        synced = [str(r["exercise"]) for r in rows]
        return len(synced) > 0, synced

    def _is_breakdown_synced(
        self,
        conn: sqlite3.Connection,
        dataset: SupervisoryDataset,
        breakdown: BreakdownPreset,
        exercise: str | None,
        manifest: SupervisoryManifest,
    ) -> bool:
        """Check whether required Tier 2 file kind(s) for a breakdown are synced."""
        req_kinds = _BREAKDOWN_REQUIRED_KINDS[breakdown]
        kind_ph = ",".join("?" for _ in req_kinds)
        if exercise is not None:
            row = conn.execute(
                f"SELECT 1 FROM synced_releases WHERE exercise = ? AND dataset_kind IN ({kind_ph}) LIMIT 1",
                [exercise, *req_kinds],
            ).fetchone()
            return row is not None
        valid_exercises = [ex for ex, spec in manifest.exercises.items() if spec.dataset == dataset]
        if not valid_exercises:
            return False
        ex_ph = ",".join("?" for _ in valid_exercises)
        row = conn.execute(
            f"SELECT 1 FROM synced_releases WHERE exercise IN ({ex_ph}) AND dataset_kind IN ({kind_ph}) LIMIT 1",
            [*valid_exercises, *req_kinds],
        ).fetchone()
        return row is not None

    def get_facts(
        self,
        dataset: SupervisoryDataset,
        manifest: SupervisoryManifest,
        *,
        banks: Sequence[str] | None = None,
        country: str | None = None,
        metrics: Sequence[str] | None = None,
        exercise: str | None = None,
        periods: Sequence[int] | None = None,
        scenario: str | None = None,
        breakdown: BreakdownPreset | None = None,
        counterparty_country: str | None = None,
        include_breakdowns: bool = False,
        sort_by: SortBy = "default",
        limit: int = 200,
    ) -> BankFactsResult:
        """Query bank-level supervisory facts with default-slice protection and Tier 2 presets."""
        if dataset not in ("transparency", "eba_stress_test", "ssm_stress_test"):
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid dataset {dataset!r}; expected 'transparency', 'eba_stress_test', or 'ssm_stress_test'.",
            )
        if sort_by not in ("default", "amount_desc"):
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid sort_by {sort_by!r}; expected 'default' or 'amount_desc'.",
            )
        if breakdown is not None:
            if breakdown not in _BREAKDOWN_REQUIRED_KINDS:
                raise CentralBankError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"Unknown breakdown preset {breakdown!r}. "
                    f"Expected one of: {sorted(_BREAKDOWN_REQUIRED_KINDS.keys())}",
                )
            if breakdown == "st_credit_by_stage" and dataset != "eba_stress_test":
                raise CentralBankError(
                    ErrorCode.INVALID_ARGUMENT,
                    "breakdown='st_credit_by_stage' requires dataset='eba_stress_test'.",
                )
            if breakdown != "st_credit_by_stage" and dataset != "transparency":
                raise CentralBankError(
                    ErrorCode.INVALID_ARGUMENT,
                    f"breakdown={breakdown!r} requires dataset='transparency'.",
                )
        if not banks and not country and not exercise:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                "get_facts requires at least one of banks, country, or exercise.",
            )
        if limit < 1 or limit > 2000:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "limit must be between 1 and 2000.")

        ex_norm = exercise.strip().upper() if exercise else None
        conn = _connect_sqlite(self._db_path)
        try:
            is_synced, _ = self._is_dataset_synced(conn, dataset, ex_norm, manifest)
            if not is_synced:
                target_label = ex_norm or dataset
                return BankFactsResult(
                    dataset=dataset,
                    exercise=ex_norm,
                    synced=False,
                    returned=0,
                    truncated=False,
                    rows=(),
                    notes=f"Supervisory data for {target_label} is not synced locally. "
                    f"Run `cbdata banks sync` to populate supervisory.sqlite.",
                )

            self._require_known_references(conn, dataset, banks, metrics)

            if breakdown is not None:
                if not self._is_breakdown_synced(conn, dataset, breakdown, ex_norm, manifest):
                    target_label = ex_norm or dataset
                    hint_ex = ex_norm or ("ST2025" if dataset == "eba_stress_test" else "TE2025")
                    return BankFactsResult(
                        dataset=dataset,
                        exercise=ex_norm,
                        synced=False,
                        returned=0,
                        truncated=False,
                        rows=(),
                        notes=f"Tier 2 granular data ({breakdown}) for {target_label} is not synced locally. "
                        f"Run `cbdata banks sync --exercise {hint_ex} --granular` to populate supervisory.sqlite.",
                    )
                if breakdown == "sovereign_by_country":
                    return query_sovereign_by_country(
                        conn,
                        self._resolve_bank_ids,
                        banks=banks,
                        country=country,
                        metrics=metrics,
                        exercise=ex_norm,
                        periods=periods,
                        counterparty_country=counterparty_country,
                        include_breakdowns=include_breakdowns,
                        sort_by=sort_by,
                        limit=limit,
                    )
                if breakdown == "st_credit_by_stage":
                    return query_st_credit_by_stage(
                        conn,
                        self._resolve_bank_ids,
                        banks=banks,
                        country=country,
                        metrics=metrics,
                        exercise=ex_norm,
                        periods=periods,
                        scenario=scenario,
                        counterparty_country=counterparty_country,
                        sort_by=sort_by,
                        limit=limit,
                    )
                return query_credit_breakdown(
                    conn,
                    self._resolve_bank_ids,
                    breakdown=breakdown,
                    banks=banks,
                    country=country,
                    metrics=metrics,
                    exercise=ex_norm,
                    periods=periods,
                    counterparty_country=counterparty_country,
                    include_breakdowns=include_breakdowns,
                    sort_by=sort_by,
                    limit=limit,
                )

            if dataset == "transparency":
                return query_transparency(
                    conn,
                    self._resolve_bank_ids,
                    banks=banks,
                    country=country,
                    metrics=metrics,
                    exercise=ex_norm,
                    periods=periods,
                    include_breakdowns=include_breakdowns,
                    sort_by=sort_by,
                    limit=limit,
                )
            if dataset == "eba_stress_test":
                return query_eba_st(
                    conn,
                    self._resolve_bank_ids,
                    banks=banks,
                    country=country,
                    metrics=metrics,
                    exercise=ex_norm,
                    periods=periods,
                    scenario=scenario,
                    sort_by=sort_by,
                    limit=limit,
                )
            return query_ssm_st(
                conn,
                self._resolve_bank_ids,
                normalize_bank_name,
                banks=banks,
                country=country,
                exercise=ex_norm,
                limit=limit,
            )
        finally:
            conn.close()
