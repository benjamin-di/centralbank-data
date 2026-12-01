"""Synchronous core service facade shared by Python SDK, CLI, and MCP."""

from __future__ import annotations

import datetime
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from centralbank_data.cache import CacheStore
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.indicators import CANONICAL_INDICATORS, IndicatorMember, align_as_of
from centralbank_data.models import (
    DatasetInfo,
    DimensionInfo,
    IndicatorComparison,
    IndicatorComparisonEntry,
    ProviderStatus,
    SearchHit,
    SeriesData,
    SeriesID,
    parse_iso_date,
)
from centralbank_data.providers.base import Provider
from centralbank_data.providers.registry import build_providers
from centralbank_data.supervisory.service import SupervisoryService
from centralbank_data.telemetry import current_metrics, map_with_context
from centralbank_data.transport import Transport

_MAX_CONCURRENT_WORKERS = 6
_UNBOUNDED_SCHEMA_LIMIT = 100_000
_LIVE_PAGINATED_PROVIDERS = frozenset({"bdp"})


def _filter_and_paginate_dimensions(
    dimensions: list[DimensionInfo],
    *,
    code_filter: str | None,
    limit: int,
    offset: int,
) -> tuple[list[DimensionInfo], int]:
    """Filter and paginate cached full DimensionInfo lists locally."""
    needle = code_filter.lower().strip() if code_filter else None
    out: list[DimensionInfo] = []
    max_remaining = 0
    for d in dimensions:
        all_codes = d.codes
        if needle:
            filtered = tuple(
                (c, lbl) for c, lbl in all_codes if needle in c.lower() or needle in lbl.lower()
            )
        else:
            filtered = all_codes
        total = len(filtered)
        page = filtered[offset : offset + limit]
        if offset + limit < total:
            max_remaining = max(max_remaining, total - (offset + limit))
        out.append(
            DimensionInfo(
                dimension_id=d.dimension_id,
                position=d.position,
                name=d.name,
                codelist_id=d.codelist_id,
                codes=page,
                total_codes=total,
            )
        )
    return out, max_remaining


def _group_single_dim_unions(keys: Sequence[str]) -> list[tuple[str, list[str]]]:
    """Partition dot-separated SDMX keys into maximal groups differing in exactly 1 dimension."""
    unique_keys = list(dict.fromkeys(keys))
    parts_map = {k: tuple(k.split(".")) for k in unique_keys}
    used: set[str] = set()
    groups: list[tuple[str, list[str]]] = []

    for k in unique_keys:
        if k in used:
            continue
        parts = parts_map[k]
        if len(parts) < 2:
            continue
        best_dim = -1
        best_members: list[str] = []
        for dim_idx in range(len(parts)):
            members = [
                cand
                for cand in unique_keys
                if cand not in used
                and len(parts_map[cand]) == len(parts)
                and all(parts_map[cand][j] == parts[j] for j in range(len(parts)) if j != dim_idx)
            ]
            if len(members) > len(best_members):
                best_dim = dim_idx
                best_members = members
        if len(best_members) >= 2 and best_dim >= 0:
            vals = list(dict.fromkeys(parts_map[m][best_dim] for m in best_members))
            union_parts = list(parts)
            union_parts[best_dim] = "+".join(vals)
            groups.append((".".join(union_parts), best_members))
            used.update(best_members)
    return groups


def _slice_series(
    series: SeriesData,
    *,
    start: datetime.date | None = None,
    end: datetime.date | None = None,
    last_n: int | None = None,
) -> SeriesData:
    obs = series.observations
    if start is not None:
        obs = tuple(o for o in obs if o.date >= start)
    if end is not None:
        obs = tuple(o for o in obs if o.date <= end)
    if last_n is not None:
        obs = obs[-last_n:] if last_n > 0 else ()
    return replace(series, observations=obs)


class CentralBankService:
    """Synchronous library-first service for European & UK central bank data."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        enabled_providers: Sequence[str] | None = None,
        transport: Transport | None = None,
        clock: Callable[[], datetime.datetime] | None = None,
    ) -> None:
        self._owns_transport = transport is None
        self._transport = transport or Transport()
        self._clock = clock or (lambda: datetime.datetime.now(datetime.UTC))
        self._cache = CacheStore(cache_dir=cache_dir, clock=self._clock)
        self._cache_dir = cache_dir
        self._supervisory: SupervisoryService | None = None
        self._providers: dict[str, Provider] = build_providers(
            self._transport,
            enabled=list(enabled_providers) if enabled_providers is not None else None,
        )
        for key, prov in self._providers.items():
            self._cache.ensure_seed_indexed(key, prov.seed_hits())

    @property
    def supervisory(self) -> SupervisoryService:
        """Lazy Tier 1 bank-level supervisory service sharing transport and cache dir."""
        if self._supervisory is None:
            self._supervisory = SupervisoryService(
                cache_dir=self._cache_dir,
                transport=self._transport,
                clock=self._clock,
            )
        return self._supervisory

    def close(self) -> None:
        if self._owns_transport:
            self._transport.close()

    def _get_provider(self, provider_key: str) -> Provider:
        key = provider_key.strip().lower()
        prov = self._providers.get(key)
        if prov is None:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"Unknown or disabled provider {provider_key!r}. "
                f"Enabled: {sorted(self._providers.keys())}",
            )
        return prov

    def list_providers(self) -> list[ProviderStatus]:
        """List enabled central bank providers with catalog and breaker status."""
        out: list[ProviderStatus] = []
        for key, prov in self._providers.items():
            ds_count, synced_at, _ = self._cache.catalog_sync_info(key)
            b_open, b_ra = self._transport.breaker_status(key)
            out.append(
                ProviderStatus(
                    provider=key,
                    name=prov.config.name,
                    protocol=prov.config.protocol,
                    catalog_datasets=ds_count,
                    seed_series=len(prov.config.seed_series),
                    catalog_synced_at=synced_at,
                    breaker_open=b_open,
                    breaker_retry_after_seconds=b_ra,
                )
            )
        return out

    def sync_catalog(self, provider: str) -> tuple[int, str]:
        """Fetch and index a provider's full dataset catalog into local SQLite FTS5."""
        prov = self._get_provider(provider)
        datasets = prov.list_dataflows()
        synced_at = self._cache.put_catalog(prov.config.key, datasets, prov.seed_hits())
        return len(datasets), synced_at

    def search(
        self,
        query: str,
        *,
        provider: str | None = None,
        limit: int = 15,
    ) -> list[SearchHit]:
        """Search curated series and synced datasets using exact-ID bypass + sanitized FTS5."""
        if not isinstance(query, str) or not query.strip():
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "query must be a non-empty string.")
        if limit < 1 or limit > 50:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "limit must be between 1 and 50.")

        prov_key: str | None = None
        if provider is not None:
            prov_key = self._get_provider(provider).config.key

        # Direct exact/prefix series_id match bypass
        q_clean = query.strip()
        exact_hits: list[SearchHit] = []
        seen_ids: set[str] = set()
        for key, prov in self._providers.items():
            if prov_key is not None and key != prov_key:
                continue
            for hit in prov.seed_hits():
                if hit.id.lower() == q_clean.lower() or hit.id.lower().startswith(q_clean.lower()):
                    exact_hits.append(hit)
                    seen_ids.add(hit.id)

        fts_hits = self._cache.search_fts(q_clean, provider=prov_key, limit=limit)
        combined = list(exact_hits)
        for h in fts_hits:
            if h.id not in seen_ids:
                combined.append(h)
                seen_ids.add(h.id)
        return combined[:limit]

    def describe_dataset(
        self,
        dataset_ref: str,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[DatasetInfo, list[DimensionInfo], int]:
        """Return dataset metadata and paginated dimension codes for `<provider>:<dataset>`."""
        if ":" not in dataset_ref:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid dataset {dataset_ref!r}; expected '<provider>:<dataset>' (e.g. 'ecb:EXR').",
            )
        if limit < 1 or limit > 200:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "limit must be between 1 and 200.")
        if offset < 0:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "offset must be >= 0.")

        prov_raw, ds_id = dataset_ref.strip().split(":", 1)
        prov = self._get_provider(prov_raw)
        ds_id = ds_id.strip()
        if not ds_id:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "dataset id cannot be empty.")

        ds_info = self._cache.get_dataset(prov.config.key, ds_id)
        if ds_info is None:
            _, _, expired = self._cache.catalog_sync_info(prov.config.key)
            if not prov.config.lazy_catalog and expired:
                self.sync_catalog(prov.config.key)
                ds_info = self._cache.get_dataset(prov.config.key, ds_id)
        if ds_info is None:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"Dataset {dataset_ref!r} not found in {prov.config.key!r} catalog.",
            )

        if prov.config.key in _LIVE_PAGINATED_PROVIDERS:
            dims, remaining = prov.describe_dataset(
                ds_info,
                code_filter=code_filter,
                limit=limit,
                offset=offset,
            )
            return ds_info, dims, remaining

        cached_dims = self._cache.get_dataset_schema(prov.config.key, ds_info.dataset_id)
        metrics = current_metrics()
        if cached_dims is None:
            if metrics is not None:
                metrics.record_cache_miss()
            full_dims, _ = prov.describe_dataset(
                ds_info,
                code_filter=None,
                limit=_UNBOUNDED_SCHEMA_LIMIT,
                offset=0,
            )
            self._cache.put_dataset_schema(prov.config.key, ds_info.dataset_id, full_dims)
            cached_dims = full_dims
        elif metrics is not None:
            metrics.record_cache_hit()

        dims, remaining = _filter_and_paginate_dimensions(
            cached_dims,
            code_filter=code_filter,
            limit=limit,
            offset=offset,
        )
        return ds_info, dims, remaining

    def get_series(
        self,
        series_id: str,
        *,
        start: str | datetime.date | None = None,
        end: str | datetime.date | None = None,
        last_n: int | None = None,
        refresh: bool = False,
    ) -> SeriesData:
        """Fetch an exact series with full-series atomic replace caching and stale fallback."""
        sid = SeriesID.parse(series_id)
        prov = self._get_provider(sid.provider)
        start_dt = parse_iso_date(start, field_name="start") if start is not None else None
        end_dt = parse_iso_date(end, field_name="end") if end is not None else None
        if start_dt is not None and end_dt is not None and start_dt > end_dt:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"start ({start_dt}) cannot be after end ({end_dt}).",
            )
        if last_n is not None and last_n < 1:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "last_n must be >= 1.")

        metrics = current_metrics()
        cached = self._cache.get_series(
            str(sid),
            start=start_dt,
            end=end_dt,
            last_n=last_n,
        )
        if cached is not None:
            cached_series, last_mod, cached_etag, is_expired = cached
            if not refresh and not is_expired:
                if metrics is not None:
                    metrics.record_cache_hit()
                return cached_series
        else:
            cached_series, last_mod, cached_etag, is_expired = None, None, None, True

        if metrics is not None:
            metrics.record_cache_miss()

        try:
            ims = None if refresh else last_mod
            inm = None if refresh else cached_etag
            fetched, new_last_mod, new_etag = prov.fetch_series(
                sid,
                if_modified_since=ims,
                etag=inm,
            )
            if fetched is None and cached_series is not None:
                # HTTP 304 Not Modified — bump fetched_at without rewriting rows
                now_iso = self._clock().isoformat()
                self._cache.touch_series_fetched_at(str(sid), now_iso)
                return replace(cached_series, fetched_at=now_iso, stale=False)
            if fetched is None:
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    f"Provider returned 304 for uncached series {sid}.",
                )
            stamped = replace(fetched, fetched_at=self._clock().isoformat(), stale=False)
            self._cache.put_series(
                stamped,
                last_modified_header=new_last_mod,
                etag_header=new_etag,
            )
            return _slice_series(stamped, start=start_dt, end=end_dt, last_n=last_n)
        except CentralBankError as exc:
            if exc.code == ErrorCode.RESPONSE_TOO_LARGE and (
                start_dt is not None or last_n is not None
            ):
                bounded = prov.select_series(
                    sid.dataset,
                    sid.key,
                    start=start_dt,
                    end=end_dt,
                    last_n=last_n,
                )
                if not bounded:
                    raise CentralBankError(
                        ErrorCode.NOT_FOUND,
                        f"No observations returned for {sid}.",
                    ) from exc
                stamped = replace(bounded[0], fetched_at=self._clock().isoformat(), stale=False)
                return _slice_series(stamped, start=start_dt, end=end_dt, last_n=last_n)
            if (
                cached_series is not None
                and not refresh
                and exc.code in {ErrorCode.PROVIDER_UNAVAILABLE, ErrorCode.RATE_LIMITED}
            ):
                if metrics is not None:
                    metrics.record_stale_served()
                return replace(cached_series, stale=True)
            raise

    def prefetch_sdmx_unions(
        self,
        series_ids: Sequence[str],
        *,
        start: str | datetime.date | None = None,
        end: str | datetime.date | None = None,
        last_n: int | None = None,
        refresh: bool = False,
    ) -> dict[str, SeriesData]:
        """Batch cold same-dataset SDMX keys differing in 1 dimension into 1 '+' union HTTP call."""
        start_dt = parse_iso_date(start, field_name="start") if start is not None else None
        end_dt = parse_iso_date(end, field_name="end") if end is not None else None
        if start_dt is not None and end_dt is not None and start_dt > end_dt:
            return {}
        if last_n is not None and last_n < 1:
            return {}

        cold_by_ds: dict[tuple[str, str], list[tuple[str, SeriesID]]] = {}
        for raw_id in series_ids:
            try:
                sid = SeriesID.parse(raw_id)
                prov = self._get_provider(sid.provider)
            except CentralBankError:
                continue
            if not prov.config.has_key_col or not hasattr(prov, "fetch_series_union"):
                continue
            if not refresh:
                cached = self._cache.get_series(str(sid), last_n=1)
                if cached is not None and not cached[3]:
                    continue
            cold_by_ds.setdefault((sid.provider, sid.dataset), []).append((raw_id, sid))

        tasks: list[tuple[str, str, str, list[tuple[str, SeriesID]]]] = []
        for (prov_key, ds_id), pairs in cold_by_ds.items():
            if len(pairs) < 2:
                continue
            by_key_raw = {sid.key: (raw_id, sid) for raw_id, sid in pairs}
            for union_key, member_keys in _group_single_dim_unions(list(by_key_raw.keys())):
                tasks.append((prov_key, ds_id, union_key, [by_key_raw[mk] for mk in member_keys]))

        if not tasks:
            return {}

        def _run_union(
            task: tuple[str, str, str, list[tuple[str, SeriesID]]],
        ) -> dict[str, SeriesData]:
            prov_key, ds_id, union_key, members = task
            prov = self._providers[prov_key]
            fetch_union = getattr(prov, "fetch_series_union", None)
            if not callable(fetch_union):
                return {}
            try:
                by_key, new_lm, new_etag = fetch_union(ds_id, union_key)
            except CentralBankError:
                return {}
            out: dict[str, SeriesData] = {}
            metrics = current_metrics()
            now_iso = self._clock().isoformat()
            for raw_id, sid in members:
                item = by_key.get(sid.key)
                if item is None:
                    continue
                if metrics is not None:
                    metrics.record_cache_miss()
                stamped = replace(item, fetched_at=now_iso, stale=False)
                self._cache.put_series(
                    stamped,
                    last_modified_header=new_lm,
                    etag_header=new_etag,
                )
                out[raw_id] = _slice_series(stamped, start=start_dt, end=end_dt, last_n=last_n)
            return out

        merged: dict[str, SeriesData] = {}
        if len(tasks) == 1:
            merged.update(_run_union(tasks[0]))
        else:
            with ThreadPoolExecutor(max_workers=min(_MAX_CONCURRENT_WORKERS, len(tasks))) as pool:
                for chunk in map_with_context(pool, _run_union, tasks):
                    merged.update(chunk)
        return merged

    def select(
        self,
        provider: str,
        dataset: str,
        key_pattern: str,
        *,
        start: str | datetime.date | None = None,
        end: str | datetime.date | None = None,
        last_n: int | None = None,
    ) -> list[SeriesData]:
        """Uncached multi-series wildcard query; requires start or last_n."""
        prov = self._get_provider(provider)
        start_dt = parse_iso_date(start, field_name="start") if start is not None else None
        end_dt = parse_iso_date(end, field_name="end") if end is not None else None
        if start_dt is None and last_n is None:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                "select() requires either start or last_n to bound response size.",
            )
        if last_n is not None and last_n < 1:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "last_n must be >= 1.")
        return prov.select_series(
            dataset.strip(),
            key_pattern.strip(),
            start=start_dt,
            end=end_dt,
            last_n=last_n,
        )

    def revalidate_series(self, series_id: str) -> str:
        """Conditionally revalidate one series upstream (preserving validators even if unexpired)."""
        sid = SeriesID.parse(series_id)
        prov = self._get_provider(sid.provider)
        cached = self._cache.get_series(str(sid), last_n=1)
        last_mod = cached[1] if cached is not None else None
        cached_etag = cached[2] if cached is not None else None
        fetched, new_last_mod, new_etag = prov.fetch_series(
            sid,
            if_modified_since=last_mod,
            etag=cached_etag,
        )
        now_iso = self._clock().isoformat()
        if fetched is None and cached is not None:
            self._cache.touch_series_fetched_at(str(sid), now_iso)
            return "304"
        if fetched is None:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Provider returned 304 for uncached series {sid}.",
            )
        stamped = replace(fetched, fetched_at=now_iso, stale=False)
        self._cache.put_series(
            stamped,
            last_modified_header=new_last_mod,
            etag_header=new_etag,
        )
        return "200"

    def compare_indicators(
        self,
        indicator: str,
        *,
        providers: Sequence[str] | None = None,
        countries: Sequence[str] | None = None,
        as_of: str | datetime.date | None = None,
        compare_to: str | datetime.date | None = None,
        refresh: bool = False,
    ) -> IndicatorComparison:
        """Compare one canonical macro indicator across multiple central banks with step/forward-fill."""
        ind_key = indicator.strip().lower()
        ind_def = CANONICAL_INDICATORS.get(ind_key)
        if ind_def is None:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Unknown indicator {indicator!r}. Available: {sorted(CANONICAL_INDICATORS.keys())}",
            )
        as_of_dt = (
            parse_iso_date(as_of, field_name="as_of") if as_of is not None else self._clock().date()
        )
        compare_to_dt = (
            parse_iso_date(compare_to, field_name="compare_to") if compare_to is not None else None
        )
        wanted = {p.strip().lower() for p in providers} if providers is not None else None
        if countries is None:
            selected = [
                member
                for member in ind_def.members
                if member.default_member
                and (wanted is None or member.provider in wanted)
                and member.provider in self._providers
            ]
        else:
            norm_countries = {c.strip().upper() for c in countries if c.strip()}
            include_all = "ALL" in norm_countries or "*" in norm_countries
            selected = [
                member
                for member in ind_def.members
                if (include_all or member.country.upper() in norm_countries)
                and (wanted is None or member.provider in wanted)
                and member.provider in self._providers
            ]
        if not selected:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"No enabled providers matched indicator {ind_key!r} with filter "
                f"providers={providers!r}, countries={countries!r}.",
            )

        prefetched = (
            self.prefetch_sdmx_unions([m.series_id for m in selected], refresh=refresh)
            if len(selected) >= 2
            else {}
        )

        def _fetch_member(member: IndicatorMember) -> IndicatorComparisonEntry:
            try:
                series = prefetched.get(member.series_id)
                if series is None and not refresh:
                    pts = self._cache.get_series_points(
                        member.series_id,
                        as_of=as_of_dt,
                        compare_to=compare_to_dt,
                    )
                    if pts is not None:
                        fetched_at, latest, aligned, cmp_aligned, is_expired = pts
                        if not is_expired:
                            m = current_metrics()
                            if m is not None:
                                m.record_cache_hit()
                            warm_delta: float | None = None
                            if (
                                aligned is not None
                                and aligned.value is not None
                                and cmp_aligned is not None
                                and cmp_aligned.value is not None
                            ):
                                warm_delta = round(aligned.value - cmp_aligned.value, 6)
                            return IndicatorComparisonEntry(
                                provider=member.provider,
                                series_id=member.series_id,
                                ok=True,
                                unit=member.unit,
                                notes=member.notes,
                                country=member.country or None,
                                frequency=member.frequency,
                                as_of_period=aligned.period if aligned else None,
                                as_of_value=aligned.value if aligned else None,
                                compare_to_period=cmp_aligned.period if cmp_aligned else None,
                                compare_to_value=cmp_aligned.value if cmp_aligned else None,
                                change=warm_delta,
                                latest_period=latest.period if latest else None,
                                latest_value=latest.value if latest else None,
                                fetched_at=fetched_at,
                                stale=False,
                            )

                if series is None:
                    series = self.get_series(member.series_id, refresh=refresh)
                non_null = [o for o in series.observations if o.value is not None]
                latest = non_null[-1] if non_null else None
                aligned = align_as_of(series.observations, as_of_dt, step_fill=ind_def.step_fill)
                cmp_aligned = (
                    align_as_of(series.observations, compare_to_dt, step_fill=ind_def.step_fill)
                    if compare_to_dt is not None
                    else None
                )
                delta: float | None = None
                if (
                    aligned is not None
                    and aligned.value is not None
                    and cmp_aligned is not None
                    and cmp_aligned.value is not None
                ):
                    delta = round(aligned.value - cmp_aligned.value, 6)
                return IndicatorComparisonEntry(
                    provider=member.provider,
                    series_id=member.series_id,
                    ok=True,
                    unit=member.unit,
                    notes=member.notes,
                    country=member.country or None,
                    frequency=member.frequency,
                    as_of_period=aligned.period if aligned else None,
                    as_of_value=aligned.value if aligned else None,
                    compare_to_period=cmp_aligned.period if cmp_aligned else None,
                    compare_to_value=cmp_aligned.value if cmp_aligned else None,
                    change=delta,
                    latest_period=latest.period if latest else None,
                    latest_value=latest.value if latest else None,
                    fetched_at=series.fetched_at,
                    stale=series.stale,
                )
            except CentralBankError as exc:
                return IndicatorComparisonEntry(
                    provider=member.provider,
                    series_id=member.series_id,
                    ok=False,
                    unit=member.unit,
                    notes=member.notes,
                    country=member.country or None,
                    frequency=member.frequency,
                    error=exc.to_envelope()["error"],
                )

        if len(selected) == 1:
            entries = [_fetch_member(selected[0])]
        else:
            workers = min(_MAX_CONCURRENT_WORKERS, len(selected))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                entries = map_with_context(pool, _fetch_member, selected)

        return IndicatorComparison(
            indicator=ind_def.key,
            name=ind_def.name,
            unit=ind_def.unit,
            description=ind_def.description,
            as_of=as_of_dt.isoformat(),
            compare_to=compare_to_dt.isoformat() if compare_to_dt is not None else None,
            step_fill=ind_def.step_fill,
            entries=tuple(entries),
        )

    def status(self, *, check: bool = False) -> list[ProviderStatus]:
        """Return provider status; when check=True, run each provider's canary series check."""
        statuses = self.list_providers()
        if not check:
            return statuses

        def _check_one(st: ProviderStatus) -> ProviderStatus:
            prov = self._providers[st.provider]
            canary_ok = False
            try:
                res = self.get_series(prov.config.canary_series_id, last_n=1, refresh=True)
                canary_ok = len(res.observations) > 0
            except CentralBankError:
                canary_ok = False
            b_open, b_ra = self._transport.breaker_status(st.provider)
            return replace(
                st,
                breaker_open=b_open,
                breaker_retry_after_seconds=b_ra,
                canary_ok=canary_ok,
            )

        if len(statuses) <= 1:
            return [_check_one(st) for st in statuses]
        workers = min(_MAX_CONCURRENT_WORKERS, len(statuses))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return map_with_context(pool, _check_one, statuses)
