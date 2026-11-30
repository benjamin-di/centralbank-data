"""Thin CLI adapter (`cbdata`): exit 0 ok, 2 usage, 1 provider/runtime error."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.service import CentralBankService


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cbdata",
        description="Query European & UK central bank data warehouses.",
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
        help="Indicator key (policy_rate, overnight_rate, gov_yield_10y, cpi_yoy).",
    )
    p_cmp.add_argument("--providers", default=None, help="Comma-separated provider filter.")
    p_cmp.add_argument("--as-of", default=None, help="ISO alignment date YYYY-MM-DD.")
    p_cmp.add_argument("--refresh", action="store_true")
    p_cmp.add_argument("--format", choices=["json", "table"], default="table")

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
                            }
                            for h in hits
                        ],
                        indent=2,
                    )
                    + "\n"
                )
            else:
                for h in hits:
                    sys.stdout.write(f"[{h.kind:7s}] {h.id}  —  {h.title}\n")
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
                            "stale": series.stale,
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
                    f"{series.series_id} ({series.title}) [{series.frequency}, unit={series.unit}]\n"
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
                as_of=args.as_of,
                refresh=args.refresh,
            )
            if args.format == "json":
                sys.stdout.write(
                    json.dumps(
                        {
                            "indicator": cmp.indicator,
                            "name": cmp.name,
                            "unit": cmp.unit,
                            "as_of": cmp.as_of,
                            "step_fill": cmp.step_fill,
                            "entries": [
                                {
                                    "provider": e.provider,
                                    "series_id": e.series_id,
                                    "ok": e.ok,
                                    "unit": e.unit,
                                    "as_of_period": e.as_of_period,
                                    "as_of_value": e.as_of_value,
                                    "latest_period": e.latest_period,
                                    "latest_value": e.latest_value,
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
                        sys.stdout.write(
                            f"  {e.provider:8s}  as_of={e.as_of_value} ({e.as_of_period})  "
                            f"latest={e.latest_value} ({e.latest_period})\n"
                        )
                    else:
                        sys.stdout.write(f"  {e.provider:8s}  ERROR: {e.error}\n")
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
