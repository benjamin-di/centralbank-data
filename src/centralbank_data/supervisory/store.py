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
    BankFactRow,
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


def _unit_of(row: sqlite3.Row) -> str | None:
    template = row["metric_template"]
    return None if template is None else _resolve_unit(str(row["item_code"]), str(template))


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
        self._staging_path = self._dir / "supervisory.sqlite.staging"
        self._clock = clock or (lambda: datetime.datetime.now(datetime.UTC))
        self._ensure_initialized()

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def staging_path(self) -> Path:
        return self._staging_path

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
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self._staging_path}{suffix}")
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

    def _load_dim_codes(
        self, conn: sqlite3.Connection, exercise_family: str
    ) -> tuple[dict[tuple[str, str], str], dict[str, tuple[str, str | None]], dict[str, int]]:
        rows = conn.execute(
            "SELECT dimension, code, label, iso_code FROM dim_codes WHERE exercise_family = ?",
            (exercise_family,),
        ).fetchall()
        labels: dict[tuple[str, str], str] = {}
        country_info: dict[str, tuple[str, str | None]] = {}
        iso_to_code: dict[str, int] = {}
        for r in rows:
            dim = str(r["dimension"])
            code = str(r["code"])
            lbl = str(r["label"])
            iso = str(r["iso_code"]).upper() if r["iso_code"] else None
            labels[(dim, code)] = lbl
            if dim == "country":
                country_info[code] = (lbl, iso)
                if iso and code.lstrip("-").isdigit():
                    iso_to_code[iso] = int(code)
        return labels, country_info, iso_to_code

    def _resolve_counterparty_country_code(
        self,
        raw: str,
        iso_to_code: dict[str, int],
        country_info: dict[str, tuple[str, str | None]],
    ) -> int | None:
        cleaned = raw.strip()
        if not cleaned:
            return None
        if cleaned.lstrip("-").isdigit():
            return int(cleaned)
        upper = cleaned.upper()
        if upper in iso_to_code:
            return iso_to_code[upper]
        for code_str, (lbl, _iso) in country_info.items():
            if lbl.strip().upper() == upper and code_str.lstrip("-").isdigit():
                return int(code_str)
        return None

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
                    return self._query_sovereign_by_country(
                        conn,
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
                    return self._query_st_credit_by_stage(
                        conn,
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
                return self._query_credit_breakdown(
                    conn,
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
                return self._query_transparency(
                    conn,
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
                return self._query_eba_st(
                    conn,
                    banks=banks,
                    country=country,
                    metrics=metrics,
                    exercise=ex_norm,
                    periods=periods,
                    scenario=scenario,
                    sort_by=sort_by,
                    limit=limit,
                )
            return self._query_ssm_st(
                conn,
                banks=banks,
                country=country,
                exercise=ex_norm,
                limit=limit,
            )
        finally:
            conn.close()

    def _query_transparency(
        self,
        conn: sqlite3.Connection,
        *,
        banks: Sequence[str] | None,
        country: str | None,
        metrics: Sequence[str] | None,
        exercise: str | None,
        periods: Sequence[int] | None,
        include_breakdowns: bool,
        sort_by: SortBy,
        limit: int,
    ) -> BankFactsResult:
        clauses: list[str] = []
        params: list[Any] = []

        explicit_agg = False
        if banks:
            bank_ids, explicit_agg = self._resolve_bank_ids(conn, banks)
            if not bank_ids:
                return BankFactsResult(
                    dataset="transparency",
                    exercise=exercise,
                    synced=True,
                    returned=0,
                    truncated=False,
                    rows=(),
                )
            placeholders = ",".join("?" for _ in bank_ids)
            clauses.append(f"f.bank_id IN ({placeholders})")
            params.extend(bank_ids)

        if not explicit_agg:
            clauses.append("i.kind != 'aggregate'")

        if country:
            clauses.append("UPPER(i.country) = ?")
            params.append(country.strip().upper())

        if exercise:
            clauses.append("f.exercise = ?")
            params.append(exercise)

        if metrics:
            m_clean = [m.strip() for m in metrics if m.strip()]
            if m_clean:
                placeholders = ",".join("?" for _ in m_clean)
                clauses.append(f"f.item_code IN ({placeholders})")
                params.extend(m_clean)

        if periods:
            p_list = [int(p) for p in periods]
            placeholders = ",".join("?" for _ in p_list)
            clauses.append(f"f.period IN ({placeholders})")
            params.extend(p_list)

        if not include_breakdowns:
            clauses.append("f.is_default_slice = 1")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = (
            "ORDER BY ABS(f.amount) DESC, f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC"
            if sort_by == "amount_desc"
            else (
                "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, "
                "f.portfolio ASC, f.exposure ASC, f.assets_stages ASC"
            )
        )
        sql = f"""
            SELECT
                f.exercise, f.domain, f.bank_id, i.canonical_lei, i.name AS bank_name,
                i.country, f.period, f.item_code, m.label AS metric_label,
                m.template AS metric_template,
                f.assets_fv, f.assets_stages, f.exposure, f.fin_inst,
                f.portfolio, f.mkt_modprod, f.mkt_risk,
                f.amount, f.n_quarters, f.fin_year_end, f.is_default_slice
            FROM transparency_facts f
            JOIN institutions i ON i.bank_id = f.bank_id
            LEFT JOIN metrics m
              ON m.dataset = 'transparency'
             AND m.exercise = f.exercise
             AND m.item_code = f.item_code
            {where_sql}
            {order_sql}
            LIMIT ?
        """
        raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
        truncated = len(raw_rows) > limit
        kept = raw_rows[:limit]

        out_rows: list[BankFactRow] = []
        for r in kept:
            dims: dict[str, int] = {}
            for col in (
                "assets_fv",
                "assets_stages",
                "exposure",
                "fin_inst",
                "portfolio",
                "mkt_modprod",
                "mkt_risk",
            ):
                val = int(r[col])
                if val != 0:
                    dims[col] = val
            out_rows.append(
                BankFactRow(
                    exercise=str(r["exercise"]),
                    dataset="transparency",
                    bank_id=int(r["bank_id"]),
                    canonical_lei=str(r["canonical_lei"] or ""),
                    bank_name=str(r["bank_name"]),
                    country=str(r["country"]),
                    period=int(r["period"]),
                    item_code=str(r["item_code"]),
                    metric_label=(
                        str(r["metric_label"]) if r["metric_label"] is not None else None
                    ),
                    unit=_unit_of(r),
                    domain=str(r["domain"]),
                    value_num=float(r["amount"]) if r["amount"] is not None else None,
                    n_quarters=int(r["n_quarters"]) if r["n_quarters"] is not None else None,
                    fin_year_end=(
                        int(r["fin_year_end"]) if r["fin_year_end"] is not None else None
                    ),
                    is_default_slice=bool(int(r["is_default_slice"])),
                    dimensions=dims if dims else None,
                )
            )
        return BankFactsResult(
            dataset="transparency",
            exercise=exercise,
            synced=True,
            returned=len(out_rows),
            truncated=truncated,
            rows=tuple(out_rows),
        )

    def _query_eba_st(
        self,
        conn: sqlite3.Connection,
        *,
        banks: Sequence[str] | None,
        country: str | None,
        metrics: Sequence[str] | None,
        exercise: str | None,
        periods: Sequence[int] | None,
        scenario: str | None,
        sort_by: SortBy,
        limit: int,
    ) -> BankFactsResult:
        clauses: list[str] = []
        params: list[Any] = []

        explicit_agg = False
        if banks:
            bank_ids, explicit_agg = self._resolve_bank_ids(conn, banks)
            if not bank_ids:
                return BankFactsResult(
                    dataset="eba_stress_test",
                    exercise=exercise,
                    synced=True,
                    returned=0,
                    truncated=False,
                    rows=(),
                )
            placeholders = ",".join("?" for _ in bank_ids)
            clauses.append(f"f.bank_id IN ({placeholders})")
            params.extend(bank_ids)

        if not explicit_agg:
            clauses.append("i.kind != 'aggregate'")

        if country:
            clauses.append("UPPER(i.country) = ?")
            params.append(country.strip().upper())

        if exercise:
            clauses.append("f.exercise = ?")
            params.append(exercise)

        if metrics:
            m_clean = [m.strip() for m in metrics if m.strip()]
            if m_clean:
                placeholders = ",".join("?" for _ in m_clean)
                clauses.append(f"f.item_code IN ({placeholders})")
                params.extend(m_clean)

        if periods:
            p_list = [int(p) for p in periods]
            placeholders = ",".join("?" for _ in p_list)
            clauses.append(f"f.period IN ({placeholders})")
            params.extend(p_list)

        if scenario:
            clauses.append("LOWER(f.scenario) = ?")
            params.append(scenario.strip().lower())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = (
            "ORDER BY ABS(f.value_num) DESC, f.exercise DESC, f.period DESC, i.name ASC, "
            "f.item_code ASC, f.scenario ASC"
            if sort_by == "amount_desc"
            else "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, f.scenario ASC"
        )
        sql = f"""
            SELECT
                f.exercise, f.bank_id, i.canonical_lei, i.name AS bank_name, i.country,
                f.period, f.item_code, m.label AS metric_label,
                m.template AS metric_template,
                f.scenario, f.value_num, f.value_text
            FROM eba_stress_test_facts f
            JOIN institutions i ON i.bank_id = f.bank_id
            LEFT JOIN metrics m
              ON m.dataset = 'eba_stress_test'
             AND m.exercise = f.exercise
             AND m.item_code = f.item_code
            {where_sql}
            {order_sql}
            LIMIT ?
        """
        raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
        truncated = len(raw_rows) > limit
        kept = raw_rows[:limit]

        out_rows = [
            BankFactRow(
                exercise=str(r["exercise"]),
                dataset="eba_stress_test",
                bank_id=int(r["bank_id"]),
                canonical_lei=str(r["canonical_lei"] or ""),
                bank_name=str(r["bank_name"]),
                country=str(r["country"]),
                period=int(r["period"]),
                item_code=str(r["item_code"]),
                metric_label=str(r["metric_label"]) if r["metric_label"] is not None else None,
                unit=_unit_of(r),
                scenario=str(r["scenario"]),
                value_num=float(r["value_num"]) if r["value_num"] is not None else None,
                value_text=str(r["value_text"]) if r["value_text"] is not None else None,
            )
            for r in kept
        ]
        return BankFactsResult(
            dataset="eba_stress_test",
            exercise=exercise,
            synced=True,
            returned=len(out_rows),
            truncated=truncated,
            rows=tuple(out_rows),
        )

    def _query_ssm_st(
        self,
        conn: sqlite3.Connection,
        *,
        banks: Sequence[str] | None,
        country: str | None,
        exercise: str | None,
        limit: int,
    ) -> BankFactsResult:
        clauses: list[str] = []
        params: list[Any] = []

        if banks:
            bank_ids, _ = self._resolve_bank_ids(conn, banks)
            bank_or: list[str] = []
            if bank_ids:
                placeholders = ",".join("?" for _ in bank_ids)
                bank_or.append(f"s.bank_id IN ({placeholders})")
                params.extend(bank_ids)
            for raw in banks:
                norm = normalize_bank_name(raw)
                if norm:
                    bank_or.append("s.bank_key LIKE ?")
                    params.append(f"%{norm}%")
            if not bank_or:
                return BankFactsResult(
                    dataset="ssm_stress_test",
                    exercise=exercise,
                    synced=True,
                    returned=0,
                    truncated=False,
                    rows=(),
                )
            clauses.append(f"({' OR '.join(bank_or)})")

        if country:
            clauses.append("UPPER(i.country) = ?")
            params.append(country.strip().upper())

        if exercise:
            clauses.append("s.exercise = ?")
            params.append(exercise)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT
                s.*, i.canonical_lei, i.country
            FROM ssm_stress_test s
            LEFT JOIN institutions i ON i.bank_id = s.bank_id
            {where_sql}
            ORDER BY s.exercise DESC, s.bank_name ASC
            LIMIT ?
        """
        raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
        truncated = len(raw_rows) > limit
        kept = raw_rows[:limit]

        out_rows = [
            BankFactRow(
                exercise=str(r["exercise"]),
                dataset="ssm_stress_test",
                bank_id=int(r["bank_id"]) if r["bank_id"] is not None else None,
                canonical_lei=(str(r["canonical_lei"]) if r["canonical_lei"] is not None else None),
                bank_name=str(r["bank_name"]),
                country=str(r["country"]) if r["country"] is not None else None,
                bank_key=str(r["bank_key"]),
                sample=str(r["sample"]) if r["sample"] is not None else None,
                max_cet1_depletion_fl=(
                    str(r["max_cet1_depletion_fl"])
                    if r["max_cet1_depletion_fl"] is not None
                    else None
                ),
                min_cet1_fl=str(r["min_cet1_fl"]) if r["min_cet1_fl"] is not None else None,
                min_lr_fl=str(r["min_lr_fl"]) if r["min_lr_fl"] is not None else None,
                max_cet1_depletion_tr=(
                    str(r["max_cet1_depletion_tr"])
                    if r["max_cet1_depletion_tr"] is not None
                    else None
                ),
                min_cet1_tr=str(r["min_cet1_tr"]) if r["min_cet1_tr"] is not None else None,
                min_lr_tr=str(r["min_lr_tr"]) if r["min_lr_tr"] is not None else None,
                cet1_ratio_start=(
                    float(r["cet1_ratio_start"]) if r["cet1_ratio_start"] is not None else None
                ),
                crr3_effect_fl=(
                    float(r["crr3_effect_fl"]) if r["crr3_effect_fl"] is not None else None
                ),
                crr3_effect_tr=(
                    float(r["crr3_effect_tr"]) if r["crr3_effect_tr"] is not None else None
                ),
                cet1_capital_eur_mn=(
                    float(r["cet1_capital_eur_mn"])
                    if r["cet1_capital_eur_mn"] is not None
                    else None
                ),
                lr_start=float(r["lr_start"]) if r["lr_start"] is not None else None,
                nii_eur_mn=float(r["nii_eur_mn"]) if r["nii_eur_mn"] is not None else None,
                llp_eur_mn=float(r["llp_eur_mn"]) if r["llp_eur_mn"] is not None else None,
                pnl_eur_mn=float(r["pnl_eur_mn"]) if r["pnl_eur_mn"] is not None else None,
                delta_nii_pp=float(r["delta_nii_pp"]) if r["delta_nii_pp"] is not None else None,
                delta_llp_pp=float(r["delta_llp_pp"]) if r["delta_llp_pp"] is not None else None,
                delta_pnl_pp=float(r["delta_pnl_pp"]) if r["delta_pnl_pp"] is not None else None,
                llp_delta_sign=str(r["llp_delta_sign"]),
            )
            for r in kept
        ]
        return BankFactsResult(
            dataset="ssm_stress_test",
            exercise=exercise,
            synced=True,
            returned=len(out_rows),
            truncated=truncated,
            rows=tuple(out_rows),
        )

    def _query_sovereign_by_country(
        self,
        conn: sqlite3.Connection,
        *,
        banks: Sequence[str] | None,
        country: str | None,
        metrics: Sequence[str] | None,
        exercise: str | None,
        periods: Sequence[int] | None,
        counterparty_country: str | None,
        include_breakdowns: bool,
        sort_by: SortBy,
        limit: int,
    ) -> BankFactsResult:
        dim_labels, country_info, iso_to_code = self._load_dim_codes(conn, "te")
        clauses: list[str] = []
        params: list[Any] = []

        explicit_agg = False
        if banks:
            bank_ids, explicit_agg = self._resolve_bank_ids(conn, banks)
            if not bank_ids:
                return BankFactsResult(
                    dataset="transparency",
                    exercise=exercise,
                    synced=True,
                    returned=0,
                    truncated=False,
                    rows=(),
                )
            placeholders = ",".join("?" for _ in bank_ids)
            clauses.append(f"f.bank_id IN ({placeholders})")
            params.extend(bank_ids)

        if not explicit_agg:
            clauses.append("i.kind != 'aggregate'")

        if country:
            clauses.append("UPPER(i.country) = ?")
            params.append(country.strip().upper())

        if exercise:
            clauses.append("f.exercise = ?")
            params.append(exercise)

        if metrics:
            m_clean = [m.strip() for m in metrics if m.strip()]
            if m_clean:
                placeholders = ",".join("?" for _ in m_clean)
                clauses.append(f"f.item_code IN ({placeholders})")
                params.extend(m_clean)

        if periods:
            p_list = [int(p) for p in periods]
            placeholders = ",".join("?" for _ in p_list)
            clauses.append(f"f.period IN ({placeholders})")
            params.extend(p_list)

        if not include_breakdowns:
            clauses.append("f.maturity = 8")

        if counterparty_country is not None:
            cc = self._resolve_counterparty_country_code(
                counterparty_country, iso_to_code, country_info
            )
            if cc is None:
                return BankFactsResult(
                    dataset="transparency",
                    exercise=exercise,
                    synced=True,
                    returned=0,
                    truncated=False,
                    rows=(),
                )
            clauses.append("f.country_code = ?")
            params.append(cc)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = (
            "ORDER BY ABS(f.amount) DESC, f.exercise DESC, f.period DESC, i.name ASC, "
            "f.item_code ASC, f.country_code ASC"
            if sort_by == "amount_desc"
            else (
                "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, "
                "f.country_code ASC, f.maturity ASC, f.accounting_portfolio ASC"
            )
        )
        sql = f"""
            SELECT
                f.exercise, f.bank_id, i.canonical_lei, i.name AS bank_name, i.country,
                f.period, f.item_code, m.label AS metric_label,
                m.template AS metric_template,
                f.country_code, f.maturity, f.accounting_portfolio, f.amount
            FROM transparency_sovereign_facts f
            JOIN institutions i ON i.bank_id = f.bank_id
            LEFT JOIN metrics m
              ON m.dataset = 'transparency'
             AND m.exercise = f.exercise
             AND m.item_code = f.item_code
            {where_sql}
            {order_sql}
            LIMIT ?
        """
        raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
        truncated = len(raw_rows) > limit
        kept = raw_rows[:limit]

        out_rows: list[BankFactRow] = []
        for r in kept:
            cc_int = int(r["country_code"])
            mat_int = int(r["maturity"])
            ap_int = int(r["accounting_portfolio"])
            dims: dict[str, int] = {
                "country_code": cc_int,
                "maturity": mat_int,
            }
            if ap_int != 0:
                dims["accounting_portfolio"] = ap_int

            labels_out: dict[str, str] = {}
            c_lbl, c_iso = country_info.get(str(cc_int), (str(cc_int), None))
            labels_out["country"] = c_lbl
            if c_iso:
                labels_out["country_iso"] = c_iso
            labels_out["maturity"] = dim_labels.get(("maturity", str(mat_int)), str(mat_int))
            if ap_int != 0:
                labels_out["accounting_portfolio"] = dim_labels.get(
                    ("accounting_portfolio", str(ap_int)), str(ap_int)
                )

            out_rows.append(
                BankFactRow(
                    exercise=str(r["exercise"]),
                    dataset="transparency",
                    bank_id=int(r["bank_id"]),
                    canonical_lei=str(r["canonical_lei"] or ""),
                    bank_name=str(r["bank_name"]),
                    country=str(r["country"]),
                    period=int(r["period"]),
                    item_code=str(r["item_code"]),
                    metric_label=(
                        str(r["metric_label"]) if r["metric_label"] is not None else None
                    ),
                    unit=_unit_of(r),
                    domain="sov",
                    value_num=float(r["amount"]) if r["amount"] is not None else None,
                    dimensions=dims,
                    dimension_labels=labels_out,
                )
            )
        return BankFactsResult(
            dataset="transparency",
            exercise=exercise,
            synced=True,
            returned=len(out_rows),
            truncated=truncated,
            rows=tuple(out_rows),
        )

    def _query_credit_breakdown(
        self,
        conn: sqlite3.Connection,
        *,
        breakdown: BreakdownPreset,
        banks: Sequence[str] | None,
        country: str | None,
        metrics: Sequence[str] | None,
        exercise: str | None,
        periods: Sequence[int] | None,
        counterparty_country: str | None,
        include_breakdowns: bool,
        sort_by: SortBy,
        limit: int,
    ) -> BankFactsResult:
        dim_labels, country_info, iso_to_code = self._load_dim_codes(conn, "te")
        clauses: list[str] = []
        params: list[Any] = []

        explicit_agg = False
        if banks:
            bank_ids, explicit_agg = self._resolve_bank_ids(conn, banks)
            if not bank_ids:
                return BankFactsResult(
                    dataset="transparency",
                    exercise=exercise,
                    synced=True,
                    returned=0,
                    truncated=False,
                    rows=(),
                )
            placeholders = ",".join("?" for _ in bank_ids)
            clauses.append(f"f.bank_id IN ({placeholders})")
            params.extend(bank_ids)

        if not explicit_agg:
            clauses.append("i.kind != 'aggregate'")

        if country:
            clauses.append("UPPER(i.country) = ?")
            params.append(country.strip().upper())

        if exercise:
            clauses.append("f.exercise = ?")
            params.append(exercise)

        if metrics:
            m_clean = [m.strip() for m in metrics if m.strip()]
            if m_clean:
                placeholders = ",".join("?" for _ in m_clean)
                clauses.append(f"f.item_code IN ({placeholders})")
                params.extend(m_clean)

        if periods:
            p_list = [int(p) for p in periods]
            placeholders = ",".join("?" for _ in p_list)
            clauses.append(f"f.period IN ({placeholders})")
            params.extend(p_list)

        if counterparty_country is not None:
            cc = self._resolve_counterparty_country_code(
                counterparty_country, iso_to_code, country_info
            )
            if cc is None:
                return BankFactsResult(
                    dataset="transparency",
                    exercise=exercise,
                    synced=True,
                    returned=0,
                    truncated=False,
                    rows=(),
                )
            clauses.append("f.country_code = ?")
            params.append(cc)

        if breakdown == "npe_by_status":
            clauses.append("f.perf_status IN (1, 2)")
        elif breakdown == "nace":
            clauses.append("f.nace_code != 0")
        elif breakdown == "credit_by_exposure" and not include_breakdowns:
            clauses.append("f.nace_code = 0")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        # Preserve Performing + Non-Performing pairing order on npe_by_status so npl_ratio is never broken
        order_sql = (
            "ORDER BY ABS(f.amount) DESC, f.exercise DESC, f.period DESC, i.name ASC, "
            "f.item_code ASC, f.exposure ASC, f.nace_code ASC"
            if (sort_by == "amount_desc" and breakdown != "npe_by_status")
            else (
                "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, "
                "f.portfolio ASC, f.exposure ASC, f.country_code ASC, "
                "f.status ASC, f.nace_code ASC, f.perf_status ASC"
            )
        )
        sql = f"""
            SELECT
                f.exercise, f.bank_id, i.canonical_lei, i.name AS bank_name, i.country,
                f.period, f.item_code, m.label AS metric_label,
                m.template AS metric_template,
                f.portfolio, f.country_code, f.exposure, f.status,
                f.perf_status, f.nace_code, f.country_rank, f.amount
            FROM transparency_credit_facts f
            JOIN institutions i ON i.bank_id = f.bank_id
            LEFT JOIN metrics m
              ON m.dataset = 'transparency'
             AND m.exercise = f.exercise
             AND m.item_code = f.item_code
            {where_sql}
            {order_sql}
            LIMIT ?
        """
        raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
        truncated = len(raw_rows) > limit
        kept = raw_rows[:limit]

        # Precompute NPL ratio for npe_by_status when both performing (1) & non-performing (2) exist
        npl_ratio_by_slice: dict[tuple[Any, ...], float] = {}
        npl_ratio_by_bpi: dict[tuple[Any, ...], float] = {}
        npl_formula = "non_performing / (performing + non_performing)"
        if breakdown == "npe_by_status":
            by_slice: dict[tuple[Any, ...], dict[int, float]] = {}
            by_bpi: dict[tuple[Any, ...], dict[int, float]] = {}
            for r in kept:
                if r["amount"] is None:
                    continue
                ps = int(r["perf_status"])
                amt = float(r["amount"])
                s_key = (
                    str(r["exercise"]),
                    int(r["bank_id"]),
                    int(r["period"]),
                    str(r["item_code"]),
                    int(r["portfolio"]),
                    int(r["country_code"]),
                    int(r["exposure"]),
                    int(r["status"]),
                    int(r["nace_code"]),
                )
                by_slice.setdefault(s_key, {})[ps] = amt
                bpi_key = (
                    str(r["exercise"]),
                    int(r["bank_id"]),
                    int(r["period"]),
                    str(r["item_code"]),
                )
                by_bpi.setdefault(bpi_key, {})[ps] = by_bpi.get(bpi_key, {}).get(ps, 0.0) + amt

            for s_key, vals in by_slice.items():
                if 1 in vals and 2 in vals and (vals[1] + vals[2]) > 0:
                    npl_ratio_by_slice[s_key] = vals[2] / (vals[1] + vals[2])
            for bpi_key, vals in by_bpi.items():
                if 1 in vals and 2 in vals and (vals[1] + vals[2]) > 0:
                    npl_ratio_by_bpi[bpi_key] = vals[2] / (vals[1] + vals[2])

        out_rows: list[BankFactRow] = []
        any_npl_computed = False
        for r in kept:
            port_int = int(r["portfolio"])
            cc_int = int(r["country_code"])
            exp_int = int(r["exposure"])
            stat_int = int(r["status"])
            ps_int = int(r["perf_status"])
            nace_int = int(r["nace_code"])

            dims: dict[str, int] = {}
            labels_out: dict[str, str] = {}

            if port_int != 0 or breakdown == "credit_by_exposure":
                dims["portfolio"] = port_int
                labels_out["portfolio"] = dim_labels.get(
                    ("portfolio", str(port_int)), str(port_int)
                )
            if exp_int != 0 or breakdown == "credit_by_exposure":
                dims["exposure"] = exp_int
                labels_out["exposure"] = dim_labels.get(("exposure", str(exp_int)), str(exp_int))
            if cc_int != 0 or breakdown == "credit_by_exposure":
                dims["country_code"] = cc_int
                c_lbl, c_iso = country_info.get(str(cc_int), (str(cc_int), None))
                labels_out["country"] = c_lbl
                if c_iso:
                    labels_out["country_iso"] = c_iso
            if stat_int != 0 or breakdown == "npe_by_status":
                dims["status"] = stat_int
                labels_out["status"] = dim_labels.get(("status", str(stat_int)), str(stat_int))
            if ps_int != 0 or breakdown == "npe_by_status":
                dims["perf_status"] = ps_int
                labels_out["perf_status"] = dim_labels.get(
                    ("perf_status", str(ps_int)), str(ps_int)
                )
            if nace_int != 0:
                dims["nace_code"] = nace_int
                labels_out["nace"] = dim_labels.get(("nace_codes", str(nace_int)), str(nace_int))

            row_npl: float | None = None
            row_formula: str | None = None
            if breakdown == "npe_by_status":
                s_key = (
                    str(r["exercise"]),
                    int(r["bank_id"]),
                    int(r["period"]),
                    str(r["item_code"]),
                    port_int,
                    cc_int,
                    exp_int,
                    stat_int,
                    nace_int,
                )
                bpi_key = (
                    str(r["exercise"]),
                    int(r["bank_id"]),
                    int(r["period"]),
                    str(r["item_code"]),
                )
                row_npl = npl_ratio_by_slice.get(s_key, npl_ratio_by_bpi.get(bpi_key))
                if row_npl is not None:
                    row_formula = npl_formula
                    any_npl_computed = True

            out_rows.append(
                BankFactRow(
                    exercise=str(r["exercise"]),
                    dataset="transparency",
                    bank_id=int(r["bank_id"]),
                    canonical_lei=str(r["canonical_lei"] or ""),
                    bank_name=str(r["bank_name"]),
                    country=str(r["country"]),
                    period=int(r["period"]),
                    item_code=str(r["item_code"]),
                    metric_label=(
                        str(r["metric_label"]) if r["metric_label"] is not None else None
                    ),
                    unit=_unit_of(r),
                    domain="cre",
                    value_num=float(r["amount"]) if r["amount"] is not None else None,
                    dimensions=dims if dims else None,
                    dimension_labels=labels_out if labels_out else None,
                    npl_ratio=row_npl,
                    npl_ratio_formula=row_formula,
                )
            )
        notes = f"npl_ratio = {npl_formula}" if any_npl_computed else None
        return BankFactsResult(
            dataset="transparency",
            exercise=exercise,
            synced=True,
            returned=len(out_rows),
            truncated=truncated,
            rows=tuple(out_rows),
            notes=notes,
        )

    def _query_st_credit_by_stage(
        self,
        conn: sqlite3.Connection,
        *,
        banks: Sequence[str] | None,
        country: str | None,
        metrics: Sequence[str] | None,
        exercise: str | None,
        periods: Sequence[int] | None,
        scenario: str | None,
        counterparty_country: str | None,
        sort_by: SortBy,
        limit: int,
    ) -> BankFactsResult:
        dim_labels, country_info, iso_to_code = self._load_dim_codes(conn, "st")
        clauses: list[str] = []
        params: list[Any] = []

        explicit_agg = False
        if banks:
            bank_ids, explicit_agg = self._resolve_bank_ids(conn, banks)
            if not bank_ids:
                return BankFactsResult(
                    dataset="eba_stress_test",
                    exercise=exercise,
                    synced=True,
                    returned=0,
                    truncated=False,
                    rows=(),
                )
            placeholders = ",".join("?" for _ in bank_ids)
            clauses.append(f"f.bank_id IN ({placeholders})")
            params.extend(bank_ids)

        if not explicit_agg:
            clauses.append("i.kind != 'aggregate'")

        if country:
            clauses.append("UPPER(i.country) = ?")
            params.append(country.strip().upper())

        if exercise:
            clauses.append("f.exercise = ?")
            params.append(exercise)

        if metrics:
            m_clean = [m.strip() for m in metrics if m.strip()]
            if m_clean:
                placeholders = ",".join("?" for _ in m_clean)
                clauses.append(f"f.item_code IN ({placeholders})")
                params.extend(m_clean)

        if periods:
            p_list = [int(p) for p in periods]
            placeholders = ",".join("?" for _ in p_list)
            clauses.append(f"f.period IN ({placeholders})")
            params.extend(p_list)

        if scenario:
            clauses.append("LOWER(f.scenario) = ?")
            params.append(scenario.strip().lower())

        if counterparty_country is not None:
            cc = self._resolve_counterparty_country_code(
                counterparty_country, iso_to_code, country_info
            )
            if cc is None:
                return BankFactsResult(
                    dataset="eba_stress_test",
                    exercise=exercise,
                    synced=True,
                    returned=0,
                    truncated=False,
                    rows=(),
                )
            clauses.append("f.country_code = ?")
            params.append(cc)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = (
            "ORDER BY ABS(f.amount) DESC, f.exercise DESC, f.period DESC, i.name ASC, "
            "f.item_code ASC, f.approach ASC, f.scenario ASC"
            if sort_by == "amount_desc"
            else (
                "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, "
                "f.approach ASC, f.scenario ASC, f.ifrs9_stage ASC, "
                "f.exposure ASC, f.country_code ASC, f.perf_status ASC"
            )
        )
        sql = f"""
            SELECT
                f.exercise, f.bank_id, i.canonical_lei, i.name AS bank_name, i.country,
                f.period, f.item_code, m.label AS metric_label,
                m.template AS metric_template,
                f.approach, f.scenario, f.portfolio, f.ifrs9_stage,
                f.exposure, f.country_code, f.perf_status, f.country_rank, f.amount
            FROM eba_stress_credit_facts f
            JOIN institutions i ON i.bank_id = f.bank_id
            LEFT JOIN metrics m
              ON m.dataset = 'eba_stress_test'
             AND m.exercise = f.exercise
             AND m.item_code = f.item_code
            {where_sql}
            {order_sql}
            LIMIT ?
        """
        raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
        truncated = len(raw_rows) > limit
        kept = raw_rows[:limit]

        out_rows: list[BankFactRow] = []
        for r in kept:
            approach = str(r["approach"])
            port_int = int(r["portfolio"])
            stage_int = int(r["ifrs9_stage"])
            exp_int = int(r["exposure"])
            cc_int = int(r["country_code"])
            ps_int = int(r["perf_status"])

            dims: dict[str, int] = {
                "ifrs9_stage": stage_int,
                "exposure": exp_int,
                "perf_status": ps_int,
            }
            if port_int != 0:
                dims["portfolio"] = port_int
            if cc_int != 0:
                dims["country_code"] = cc_int

            labels_out: dict[str, str] = {
                "approach": approach,
                "ifrs9_stage": dim_labels.get(("ifrs9_stages", str(stage_int)), str(stage_int)),
                "exposure": dim_labels.get(("exposure", str(exp_int)), str(exp_int)),
                "perf_status": dim_labels.get(("perf_status", str(ps_int)), str(ps_int)),
            }
            if port_int != 0:
                labels_out["portfolio"] = dim_labels.get(
                    ("portfolio", str(port_int)), str(port_int)
                )
            if cc_int != 0:
                c_lbl, c_iso = country_info.get(str(cc_int), (str(cc_int), None))
                labels_out["country"] = c_lbl
                if c_iso:
                    labels_out["country_iso"] = c_iso

            out_rows.append(
                BankFactRow(
                    exercise=str(r["exercise"]),
                    dataset="eba_stress_test",
                    bank_id=int(r["bank_id"]),
                    canonical_lei=str(r["canonical_lei"] or ""),
                    bank_name=str(r["bank_name"]),
                    country=str(r["country"]),
                    period=int(r["period"]),
                    item_code=str(r["item_code"]),
                    metric_label=(
                        str(r["metric_label"]) if r["metric_label"] is not None else None
                    ),
                    unit=_unit_of(r),
                    domain=approach,
                    scenario=str(r["scenario"]),
                    value_num=float(r["amount"]) if r["amount"] is not None else None,
                    dimensions=dims,
                    dimension_labels=labels_out,
                )
            )
        return BankFactsResult(
            dataset="eba_stress_test",
            exercise=exercise,
            synced=True,
            returned=len(out_rows),
            truncated=truncated,
            rows=tuple(out_rows),
        )
