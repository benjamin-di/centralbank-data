"""Hypothesis property tests for SQLite WAL full-replace cache and sanitized FTS5 search."""

from __future__ import annotations

import datetime
import sqlite3
from pathlib import Path
from typing import Any

from hypothesis import example, given
from hypothesis import strategies as st

from centralbank_data.cache import CacheStore
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.service import CentralBankService
from centralbank_data.transport import HttpResponse
from tests.conftest import FakeTransport


def _make_csv(rows: list[tuple[str, float]]) -> bytes:
    lines = ["KEY,FREQ,TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT,UNIT_MULT,TITLE"]
    for dt_str, val in rows:
        lines.append(f"EXR.D.USD.EUR.SP00.A,D,{dt_str},{val},A,USD,0,EUR/USD")
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_pragma_user_version_mismatch_rebuilds_cache_cleanly(tmp_path: Path) -> None:
    db = tmp_path / "store.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE legacy_junk (x INT)")
    conn.execute("PRAGMA user_version = 999")
    conn.commit()
    conn.close()

    store = CacheStore(cache_dir=tmp_path)
    conn2 = sqlite3.connect(store.db_path)
    try:
        ver = conn2.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            r[0]
            for r in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert ver == 1
        assert "legacy_junk" not in tables
        assert "series_meta" in tables and "observations" in tables
    finally:
        conn2.close()


def test_stale_cache_served_on_provider_failure(tmp_path: Path) -> None:
    clock = [datetime.datetime(2026, 11, 27, 12, 0, tzinfo=datetime.UTC)]
    transport = FakeTransport(
        {
            "/data/EXR/D.USD.EUR.SP00.A": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A",
                {},
                _make_csv([("2026-11-26", 1.09), ("2026-11-27", 1.10)]),
            )
        }
    )
    svc = CentralBankService(cache_dir=tmp_path, transport=transport, clock=lambda: clock[0])
    s1 = svc.get_series("ecb:EXR:D.USD.EUR.SP00.A")
    assert s1.stale is False
    assert len(s1.observations) == 2

    # Advance past 6h TTL and fail upstream
    clock[0] += datetime.timedelta(hours=12)
    transport._routes["/data/EXR/D.USD.EUR.SP00.A"] = CentralBankError(
        ErrorCode.PROVIDER_UNAVAILABLE, "upstream down"
    )
    s2 = svc.get_series("ecb:EXR:D.USD.EUR.SP00.A")
    assert s2.stale is True
    assert [o.value for o in s2.observations] == [1.09, 1.10]


@given(
    ops=st.lists(
        st.one_of(
            # ("get", start_idx_or_none, end_idx_or_none, last_n_or_none, refresh)
            st.tuples(
                st.just("get"),
                st.one_of(st.none(), st.integers(0, 4)),
                st.one_of(st.none(), st.integers(0, 4)),
                st.one_of(st.none(), st.integers(1, 5)),
                st.booleans(),
            ),
            # ("revise", new_rows) — upstream revises or withdraws dates
            st.tuples(
                st.just("revise"),
                st.lists(
                    st.tuples(
                        st.sampled_from(
                            ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]
                        ),
                        st.floats(
                            min_value=0.5, max_value=2.0, allow_nan=False, allow_infinity=False
                        ).map(lambda x: round(x, 4)),
                    ),
                    min_size=1,
                    max_size=5,
                    unique_by=lambda p: p[0],
                ),
            ),
            # ("tick", hours) — advance clock
            st.tuples(st.just("tick"), st.integers(1, 10)),
        ),
        min_size=3,
        max_size=12,
    )
)
def test_property_cache_matches_oracle_across_revisions_withdrawals_and_clock(
    tmp_path_factory: object,
    ops: list[tuple[Any, ...]],
) -> None:
    import tempfile

    dates = ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]
    with tempfile.TemporaryDirectory() as td:
        clock = [datetime.datetime(2026, 11, 27, 12, 0, tzinfo=datetime.UTC)]
        upstream_rows = sorted([("2026-11-23", 1.05), ("2026-11-25", 1.07), ("2026-11-27", 1.09)])
        cached_oracle: list[tuple[str, float]] | None = None
        last_fetched_at: datetime.datetime | None = None

        transport = FakeTransport(
            {
                "/data/EXR/D.USD.EUR.SP00.A": HttpResponse(
                    200,
                    "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A",
                    {},
                    _make_csv(upstream_rows),
                )
            }
        )
        svc = CentralBankService(cache_dir=Path(td), transport=transport, clock=lambda: clock[0])

        for op in ops:
            kind = op[0]
            if kind == "tick":
                clock[0] += datetime.timedelta(hours=int(op[1]))
            elif kind == "revise":
                upstream_rows = sorted(op[1])
                transport._routes["/data/EXR/D.USD.EUR.SP00.A"] = HttpResponse(
                    200,
                    "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A",
                    {},
                    _make_csv(upstream_rows),
                )
            elif kind == "get":
                _, s_idx, e_idx, last_n, refresh = op
                start_s = dates[int(s_idx)] if s_idx is not None else None
                end_s = dates[int(e_idx)] if e_idx is not None else None
                if start_s and end_s and start_s > end_s:
                    start_s, end_s = end_s, start_s

                expired = (
                    last_fetched_at is None
                    or (clock[0] - last_fetched_at).total_seconds() > 6 * 3600
                )
                if refresh or expired or cached_oracle is None:
                    cached_oracle = list(upstream_rows)
                    last_fetched_at = clock[0]

                res = svc.get_series(
                    "ecb:EXR:D.USD.EUR.SP00.A",
                    start=start_s,
                    end=end_s,
                    last_n=int(last_n) if last_n is not None else None,
                    refresh=bool(refresh),
                )
                expected = list(cached_oracle)
                if start_s is not None:
                    expected = [r for r in expected if r[0] >= start_s]
                if end_s is not None:
                    expected = [r for r in expected if r[0] <= end_s]
                if last_n is not None:
                    expected = expected[-int(last_n) :]
                assert [(o.period, o.value) for o in res.observations] == expected


@given(query=st.text(min_size=1, max_size=80))
@example(query="EUR/USD")
@example(query="10-year yield")
@example(query="ecb:FM:D.U2.EUR.4F.KR.DFR.LEV")
@example(query='NOT rate OR "broken')
@example(query="***///---:::")
def test_property_fts5_search_never_raises_operational_error(
    tmp_path_factory: object,
    query: str,
) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        svc = CentralBankService(cache_dir=Path(td), transport=FakeTransport())
        if not query.strip():
            return
        hits = svc.search(query, limit=10)
        assert isinstance(hits, list)
        assert len(hits) <= 10
