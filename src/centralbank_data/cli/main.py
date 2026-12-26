"""Thin CLI adapter (`cbdata`): exit 0 ok, 2 usage, 1 provider/runtime error."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, get_args

from centralbank_data.cache import PARTIAL_HISTORY
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.indicators import CANONICAL_INDICATORS
from centralbank_data.service import CentralBankService
from centralbank_data.supervisory.models import BreakdownPreset


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cbdata",
        description="Search central bank and official economic data and compare countries.",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Override local SQLite cache directory (default: $CBDATA_CACHE_DIR or XDG cache).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_prov = sub.add_parser("providers", help="List enabled central bank providers.")
    p_prov.add_argument("--format", choices=["json", "table"], default="table")

    p_search = sub.add_parser("search", help="Search curated series and synced datasets.")
    p_search.add_argument("query", help="Plain-English query or series_id prefix.")
    p_search.add_argument("--provider", default=None)
    p_search.add_argument("--limit", type=int, default=15)
    p_search.add_argument("--format", choices=["json", "table"], default="table")

    p_desc = sub.add_parser("describe", help="Inspect dataset dimensions and codes.")
    p_desc.add_argument("dataset", help="Dataset ref '<provider>:<dataset>' (e.g. ecb:EXR).")
    p_desc.add_argument("--filter", dest="code_filter", default=None)
    p_desc.add_argument("--limit", type=int, default=20)
    p_desc.add_argument("--offset", type=int, default=0)
    p_desc.add_argument("--format", choices=["json", "table"], default="table")

    p_fetch = sub.add_parser("fetch", help="Fetch observations for an exact series_id.")
    p_fetch.add_argument("series_id", help="Exact '<provider>:<dataset>:<key>'.")
    p_fetch.add_argument("--start", default=None, help="ISO start date YYYY-MM-DD.")
    p_fetch.add_argument("--end", default=None, help="ISO end date YYYY-MM-DD.")
    p_fetch.add_argument("--last-n", type=int, default=None, help="Return last N observations.")
    p_fetch.add_argument("--refresh", action="store_true", help="Bypass cache TTL.")
    p_fetch.add_argument("--format", choices=["json", "csv", "table"], default="table")

    p_sync = sub.add_parser("sync-catalog", help="Sync a provider's dataflow catalog.")
    p_sync.add_argument("--provider", required=True)

    p_cmp = sub.add_parser("compare", help="Compare a canonical macro indicator across banks.")
    p_cmp.add_argument(
        "indicator",
        help=f"Indicator key ({', '.join(CANONICAL_INDICATORS)}).",
    )
    p_cmp.add_argument("--providers", default=None, help="Comma-separated provider filter.")
    p_cmp.add_argument(
        "--countries", default=None, help="Comma-separated ISO-2 codes, or ALL for every country."
    )
    p_cmp.add_argument("--as-of", default=None, help="ISO alignment date YYYY-MM-DD.")
    p_cmp.add_argument("--compare-to", default=None, help="Earlier ISO date to report a change.")
    p_cmp.add_argument("--refresh", action="store_true")
    p_cmp.add_argument("--format", choices=["json", "table"], default="table")

    p_banks = sub.add_parser("banks", help="Tier 1 bank-level supervisory panel (EBA/SSM).")
    banks_sub = p_banks.add_subparsers(dest="banks_command", required=True)

    pb_sync = banks_sub.add_parser("sync", help="Sync pinned supervisory releases into SQLite.")
    pb_sync.add_argument(
        "--exercises",
        "--exercise",
        dest="exercises",
        default=None,
        help="Comma-separated exercise keys (e.g. TE2025,ST2025,SSM2025). Default: all.",
    )
    pb_sync.add_argument(
        "--granular",
        action="store_true",
        help="Also stream-download and ingest Tier 2 heavy granular datasets.",
    )
    pb_sync.add_argument(
        "--datasets",
        default=None,
        help="Comma-separated Tier 2 dataset kinds/aliases (e.g. sov,cre,st_cre).",
    )
    pb_sync.add_argument("--no-verify-sha256", action="store_true")
    pb_sync.add_argument("--format", choices=["json", "table"], default="table")

    pb_search = banks_sub.add_parser("search", help="Search banks by name or LEI.")
    pb_search.add_argument("query", help="Bank name, canonical LEI, historical LEI, or pseudo-LEI.")
    pb_search.add_argument("--country", default=None)
    pb_search.add_argument("--include-aggregates", action="store_true")
    pb_search.add_argument("--limit", type=int, default=20)
    pb_search.add_argument("--format", choices=["json", "table"], default="table")

    pb_metrics = banks_sub.add_parser("metrics", help="List or search supervisory metrics.")
    pb_metrics.add_argument("dataset", choices=["transparency", "eba_stress_test"])
    pb_metrics.add_argument("--exercise", default=None)
    pb_metrics.add_argument("--query", default=None)
    pb_metrics.add_argument("--template", default=None)
    pb_metrics.add_argument("--limit", type=int, default=25)
    pb_metrics.add_argument("--format", choices=["json", "table"], default="table")

    pb_fetch = banks_sub.add_parser("fetch", help="Fetch bank-level supervisory facts.")
    pb_fetch.add_argument("dataset", choices=["transparency", "eba_stress_test", "ssm_stress_test"])
    pb_fetch.add_argument("--banks", default=None, help="Comma-separated bank names or LEIs.")
    pb_fetch.add_argument("--country", default=None)
    pb_fetch.add_argument("--metrics", default=None, help="Comma-separated item codes.")
    pb_fetch.add_argument("--exercise", default=None)
    pb_fetch.add_argument("--periods", default=None, help="Comma-separated YYYYMM periods.")
    pb_fetch.add_argument("--scenario", default=None)
    pb_fetch.add_argument(
        "--breakdown",
        choices=list(get_args(BreakdownPreset)),
        default=None,
        help="Preset Tier 2 breakdown query.",
    )
    pb_fetch.add_argument(
        "--counterparty-country",
        default=None,
        help="Counterparty ISO-2 country code (e.g. IT) or numeric code for Tier 2 breakdowns.",
    )
    pb_fetch.add_argument("--include-breakdowns", action="store_true")
    pb_fetch.add_argument("--limit", type=int, default=200)
    pb_fetch.add_argument("--format", choices=["json", "table"], default="table")

    pb_status = banks_sub.add_parser("status", help="Show supervisory manifest vs synced state.")
    pb_status.add_argument("--format", choices=["json", "table"], default="table")

    return parser


def _write_csv(series_id: str, rows: list[tuple[str, str, float | None, str | None]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["series_id", "period", "date", "value", "status"])
    for period, dt_iso, val, status in rows:
        writer.writerow([series_id, period, dt_iso, "" if val is None else val, status or ""])
    return buf.getvalue()


def main(argv: Sequence[str] | None = None, *, service: CentralBankService | None = None) -> int:
    """CLI entry point returning POSIX exit code (0 ok, 2 usage, 1 error)."""
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    owns_svc = service is None
    svc = service or CentralBankService(cache_dir=args.cache_dir)
    try:
        if args.command == "providers":
            items = svc.list_providers()
            if args.format == "json":
                payload: Any = [
                    {
                        "provider": p.provider,
                        "name": p.name,
                        "protocol": p.protocol,
                        "catalog_datasets": p.catalog_datasets,
                        "seed_series": p.seed_series,
                        "catalog_synced_at": p.catalog_synced_at,
                        "breaker_open": p.breaker_open,
                    }
                    for p in items
                ]
                sys.stdout.write(json.dumps(payload, indent=2) + "\n")
            else:
                for p in items:
                    sys.stdout.write(
                        f"{p.provider:8s}  {p.name:30s}  {p.protocol:10s}  "
                        f"seed={p.seed_series}  datasets={p.catalog_datasets}\n"
                    )
            return 0

        if args.command == "search":
            hits = svc.search(args.query, provider=args.provider, limit=args.limit)
            if args.format == "json":
                sys.stdout.write(
                    json.dumps(
                        [
                            {
                                "kind": h.kind,
                                "provider": h.provider,
                                "id": h.id,
                                "dataset": h.dataset,
                                "title": h.title,
                                "not_covered": list(h.not_covered),
                            }
                            for h in hits
                        ],
                        indent=2,
                    )
                    + "\n"
                )
            else:
                for h in hits:
                    gap = f"  (does not cover: {', '.join(h.not_covered)})" if h.not_covered else ""
                    sys.stdout.write(f"[{h.kind:7s}] {h.id}  —  {h.title}{gap}\n")
            return 0

        if args.command == "describe":
            ds, dims, remaining = svc.describe_dataset(
                args.dataset,
                code_filter=args.code_filter,
                limit=args.limit,
                offset=args.offset,
            )
            if args.format == "json":
                sys.stdout.write(
                    json.dumps(
                        {
                            "dataset": {
                                "provider": ds.provider,
                                "dataset_id": ds.dataset_id,
                                "name": ds.name,
                                "structure_id": ds.structure_id,
                            },
                            "remaining_codes": remaining,
                            "dimensions": [
                                {
                                    "dimension_id": d.dimension_id,
                                    "position": d.position,
                                    "name": d.name,
                                    "total_codes": d.total_codes,
                                    "codes": [{"code": c, "label": lbl} for c, lbl in d.codes],
                                }
                                for d in dims
                            ],
                        },
                        indent=2,
                    )
                    + "\n"
                )
            else:
                sys.stdout.write(f"{ds.provider}:{ds.dataset_id} — {ds.name}\n")
                for d in dims:
                    sample = ", ".join(c for c, _ in d.codes[:5])
                    sys.stdout.write(
                        f"  {d.position}. {d.dimension_id} ({d.name}, {d.total_codes} codes): {sample}\n"
                    )
            return 0

        if args.command == "fetch":
            series = svc.get_series(
                args.series_id,
                start=args.start,
                end=args.end,
                last_n=args.last_n,
                refresh=args.refresh,
            )
            if series.stale:
                sys.stderr.write(f"warning: serving stale cached data for {series.series_id}\n")
            if PARTIAL_HISTORY in series.attributes:
                sys.stderr.write(
                    f"warning: {series.series_id}: {series.attributes[PARTIAL_HISTORY]}\n"
                )
            if series.freshness in {"overdue", "inactive"}:
                sys.stderr.write(
                    f"warning: {series.series_id} is {series.freshness}: newest value is "
                    f"{series.age_days} days old ({series.latest_period})\n"
                )
            if args.format == "csv":
                sys.stdout.write(
                    _write_csv(
                        series.series_id,
                        [
                            (o.period, o.date.isoformat(), o.value, o.status)
                            for o in series.observations
                        ],
                    )
                )
            elif args.format == "json":
                sys.stdout.write(
                    json.dumps(
                        {
                            "series_id": series.series_id,
                            "title": series.title,
                            "frequency": series.frequency,
                            "unit": series.unit,
                            "unit_multiplier": series.unit_multiplier,
                            "unit_label": series.unit_label,
                            "attributes": series.attributes,
                            "stale": series.stale,
                            "freshness": series.freshness,
                            "age_days": series.age_days,
                            "latest_period": series.latest_period,
                            "latest_value": series.latest_value,
                            "last_updated": series.last_updated,
                            "source_url": series.source_url,
                            "observations": [
                                {
                                    "period": o.period,
                                    "date": o.date.isoformat(),
                                    "value": o.value,
                                    "status": o.status,
                                }
                                for o in series.observations
                            ],
                        },
                        indent=2,
                    )
                    + "\n"
                )
            else:
                sys.stdout.write(
                    f"{series.series_id} ({series.title}) "
                    f"[{series.frequency}, unit={series.unit_label}]\n"
                )
                for o in series.observations:
                    val_str = "NA" if o.value is None else f"{o.value}"
                    sys.stdout.write(f"  {o.period:12s}  {val_str}\n")
            return 0

        if args.command == "sync-catalog":
            count, synced_at = svc.sync_catalog(args.provider)
            sys.stdout.write(
                json.dumps({"provider": args.provider, "datasets": count, "synced_at": synced_at})
                + "\n"
            )
            return 0

        if args.command == "compare":
            prov_list = (
                [p.strip() for p in args.providers.split(",") if p.strip()]
                if args.providers
                else None
            )
            cmp = svc.compare_indicators(
                args.indicator,
                providers=prov_list,
                countries=(
                    [c.strip() for c in args.countries.split(",") if c.strip()]
                    if args.countries
                    else None
                ),
                as_of=args.as_of,
                compare_to=args.compare_to,
                refresh=args.refresh,
            )
            if args.format == "json":
                sys.stdout.write(
                    json.dumps(
                        {
                            "indicator": cmp.indicator,
                            "status": cmp.status,
                            "name": cmp.name,
                            "unit": cmp.unit,
                            "as_of": cmp.as_of,
                            "compare_to": cmp.compare_to,
                            "step_fill": cmp.step_fill,
                            "not_covered": list(cmp.not_covered),
                            "entries": [
                                {
                                    "provider": e.provider,
                                    "country": e.country,
                                    "series_id": e.series_id,
                                    "ok": e.ok,
                                    "unit": e.unit,
                                    "as_of_period": e.as_of_period,
                                    "as_of_value": e.as_of_value,
                                    "latest_period": e.latest_period,
                                    "latest_value": e.latest_value,
                                    "compare_to_period": e.compare_to_period,
                                    "compare_to_value": e.compare_to_value,
                                    "change": e.change,
                                    "stale": e.stale,
                                    "age_days": e.age_days,
                                    "freshness": e.freshness,
                                    "history": e.history,
                                    "fallback": e.fallback,
                                    "error": e.error,
                                }
                                for e in cmp.entries
                            ],
                        },
                        indent=2,
                    )
                    + "\n"
                )
            else:
                sys.stdout.write(
                    f"{cmp.name} ({cmp.indicator}, unit={cmp.unit}, as_of={cmp.as_of})\n"
                )
                for e in cmp.entries:
                    if e.ok:
                        change = f"  change={e.change:+.4g}" if e.change is not None else ""
                        late = (
                            f"  [{e.freshness}, {e.age_days} days old]"
                            if e.freshness in {"overdue", "inactive"}
                            else ""
                        ) + (f"  [{e.history}]" if e.history else "")
                        if e.fallback:
                            late += f"  [{e.fallback}]"
                        sys.stdout.write(
                            f"  {e.country or '--':2s}  {e.provider:14s}  "
                            f"as_of={e.as_of_value} ({e.as_of_period})  "
                            f"latest={e.latest_value} ({e.latest_period}){change}{late}\n"
                        )
                    else:
                        sys.stdout.write(
                            f"  {e.country or '--':2s}  {e.provider:14s}  ERROR: {e.error}\n"
                        )
                if cmp.not_covered:
                    sys.stdout.write(f"No series for: {', '.join(cmp.not_covered)}\n")
            if cmp.status == "failed" or (cmp.status == "partial" and args.format != "json"):
                failed = sum(not e.ok for e in cmp.entries)
                sys.stderr.write(
                    f"Comparison {cmp.status}: {failed} of {len(cmp.entries)} series failed.\n"
                )
            return 1 if cmp.status == "failed" else 0

        if args.command == "banks":
            sup = svc.supervisory
            if args.banks_command == "sync":
                ex_list = (
                    [e.strip() for e in args.exercises.split(",") if e.strip()]
                    if args.exercises
                    else None
                )
                ds_list = (
                    [d.strip() for d in args.datasets.split(",") if d.strip()]
                    if args.datasets
                    else None
                )
                synced = sup.sync(
                    ex_list,
                    verify_sha256=not args.no_verify_sha256,
                    include_granular=bool(args.granular or ds_list),
                    granular_kinds=ds_list,
                )
                if args.format == "json":
                    sys.stdout.write(
                        json.dumps(
                            [
                                {
                                    "exercise": r.exercise,
                                    "dataset": r.dataset,
                                    "files_synced": r.files_synced,
                                    "rows_loaded": r.rows_loaded,
                                    "skipped_unchanged": r.skipped_unchanged,
                                    "synced_at": r.synced_at,
                                }
                                for r in synced
                            ],
                            indent=2,
                        )
                        + "\n"
                    )
                else:
                    for r in synced:
                        tag = "skipped" if r.skipped_unchanged else f"rows={r.rows_loaded}"
                        sys.stdout.write(f"{r.exercise:8s}  {r.dataset:16s}  {tag}\n")
                return 0

            if args.banks_command == "search":
                bank_hits = sup.search_banks(
                    args.query,
                    country=args.country,
                    include_aggregates=args.include_aggregates,
                    limit=args.limit,
                )
                if args.format == "json":
                    sys.stdout.write(
                        json.dumps(
                            [
                                {
                                    "bank_id": b.bank_id,
                                    "canonical_lei": b.canonical_lei,
                                    "name": b.name,
                                    "country": b.country,
                                    "nsa": b.nsa,
                                    "kind": b.kind,
                                    "historical_leis": list(b.historical_leis),
                                }
                                for b in bank_hits
                            ],
                            indent=2,
                        )
                        + "\n"
                    )
                else:
                    for b in bank_hits:
                        sys.stdout.write(
                            f"{b.canonical_lei:20s}  {b.country:4s}  {b.name} [{b.kind}]\n"
                        )
                return 0

            if args.banks_command == "metrics":
                metric_hits = sup.list_metrics(
                    args.dataset,
                    exercise=args.exercise,
                    query=args.query,
                    template=args.template,
                    limit=args.limit,
                )
                if args.format == "json":
                    sys.stdout.write(
                        json.dumps(
                            [
                                {
                                    "dataset": m.dataset,
                                    "exercise": m.exercise,
                                    "item_code": m.item_code,
                                    "template": m.template,
                                    "category": m.category,
                                    "label": m.label,
                                    "unit": m.unit,
                                    "prev_items": list(m.prev_items),
                                }
                                for m in metric_hits
                            ],
                            indent=2,
                        )
                        + "\n"
                    )
                else:
                    for m in metric_hits:
                        sys.stdout.write(
                            f"{m.exercise:6s}  {m.item_code:10s}  {m.unit:7s}  "
                            f"{m.template:14s}  {m.label}\n"
                        )
                return 0

            if args.banks_command == "fetch":
                banks_arg = (
                    [b.strip() for b in args.banks.split(",") if b.strip()] if args.banks else None
                )
                metrics_arg = (
                    [m.strip() for m in args.metrics.split(",") if m.strip()]
                    if args.metrics
                    else None
                )
                periods_arg: list[int] | None = None
                if args.periods:
                    try:
                        periods_arg = [int(p.strip()) for p in args.periods.split(",") if p.strip()]
                    except ValueError as exc:
                        raise CentralBankError(
                            ErrorCode.INVALID_ARGUMENT,
                            f"Invalid --periods value {args.periods!r}: expected integers.",
                        ) from exc
                res = sup.get_facts(
                    args.dataset,
                    banks=banks_arg,
                    country=args.country,
                    metrics=metrics_arg,
                    exercise=args.exercise,
                    periods=periods_arg,
                    scenario=args.scenario,
                    breakdown=args.breakdown,
                    counterparty_country=args.counterparty_country,
                    include_breakdowns=args.include_breakdowns,
                    limit=args.limit,
                )
                if args.format == "json":
                    sys.stdout.write(
                        json.dumps(
                            {
                                "dataset": res.dataset,
                                "exercise": res.exercise,
                                "synced": res.synced,
                                "returned": res.returned,
                                "truncated": res.truncated,
                                "notes": res.notes,
                                "rows": [r.to_dict() for r in res.rows],
                            },
                            indent=2,
                        )
                        + "\n"
                    )
                else:
                    if not res.synced:
                        sys.stdout.write(f"unsynced: {res.notes}\n")
                    else:
                        for row in res.rows:
                            val = (
                                row.value_text
                                if row.value_text is not None
                                else (
                                    row.max_cet1_depletion_fl
                                    if row.dataset == "ssm_stress_test"
                                    else row.value_num
                                )
                            )
                            sys.stdout.write(
                                f"{row.exercise:7s}  {row.bank_name:28s}  "
                                f"{row.item_code or row.sample or '':10s}  {val}\n"
                            )
                return 0

            if args.banks_command == "status":
                st = sup.status()
                if args.format == "json":
                    sys.stdout.write(
                        json.dumps(
                            {
                                "db_path": st.db_path,
                                "manifest_exercises": list(st.manifest_exercises),
                                "synced_exercises": list(st.synced_exercises),
                                "exercises": [
                                    {
                                        "exercise": ex.exercise,
                                        "dataset": ex.dataset,
                                        "synced": ex.synced,
                                        "row_count": ex.row_count,
                                        "synced_at": ex.synced_at,
                                        "synced_kinds": list(ex.synced_kinds),
                                        "tier2_synced_kinds": list(ex.tier2_synced_kinds),
                                    }
                                    for ex in st.exercises
                                ],
                            },
                            indent=2,
                        )
                        + "\n"
                    )
                else:
                    for ex in st.exercises:
                        state = f"synced ({ex.row_count} rows)" if ex.synced else "unsynced"
                        sys.stdout.write(f"{ex.exercise:8s}  {ex.dataset:16s}  {state}\n")
                return 0

        return 2
    except CentralBankError as exc:
        sys.stderr.write(f"error [{exc.code.value}]: {exc.message}\n")
        return 2 if exc.code == ErrorCode.INVALID_ARGUMENT else 1
    finally:
        if owns_svc:
            svc.close()


if __name__ == "__main__":
    raise SystemExit(main())
