"""Synchronous core service facade shared by Python SDK, CLI, and MCP."""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

from centralbank_data.cache import PARTIAL_HISTORY, CacheStore
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.freshness import classify_freshness, default_max_age_days
from centralbank_data.indicators import (
    CANONICAL_INDICATORS,
    IndicatorMember,
    align_as_of,
    within_carry_limit,
)
from centralbank_data.models import (
    DatasetInfo,
    DimensionInfo,
    IndicatorComparison,
    IndicatorComparisonEntry,
    Observation,
    ProviderStatus,
    SearchHit,
    SeriesData,
    SeriesID,
    parse_iso_date,
)
from centralbank_data.providers.base import Provider
from centralbank_data.providers.registry import build_providers
from centralbank_data.search import (
    countries_in,
    fts_expression,
    parse_query,
    reversed_pair,
    score,
    tokenize,
)
from centralbank_data.supervisory.service import SupervisoryService
from centralbank_data.telemetry import current_metrics, map_with_context
from centralbank_data.transport import Transport, quick_fail

_MAX_CONCURRENT_WORKERS = 6
# Wait no longer than this for an upstream while an expired cached copy can answer instead.
_STALE_FALLBACK_TIMEOUT_SECONDS = 12.0
_TRANSIENT_CODES = frozenset({ErrorCode.PROVIDER_UNAVAILABLE, ErrorCode.RATE_LIMITED})
_MIN_SEARCH_SCORE = 0.5
# Below the 0.9 an exact series scores: a dataset name is a lead, not an answer.
_BEST_DATASET_SCORE = 0.89
_CATALOG_CANDIDATES = 200
_UNBOUNDED_SCHEMA_LIMIT = 100_000
_HORIZON_RE = re.compile(r"\b(?:YoY|QoQ|MoM)\b|annual rate|growth|change", re.IGNORECASE)
_FREQUENCY_WORDS = {"D": "daily", "B": "daily", "M": "monthly", "Q": "quarterly", "A": "annual"}
_HEADLINE_SERIES = frozenset(
    m.series_id for d in CANONICAL_INDICATORS.values() for m in d.members if m.default_member
) | {"ecb:BSI:M.U2.Y.V.M30.X.I.U2.2300.Z01.A"}  # M3 growth, the ECB's reference aggregate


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


# More series in one request could exceed the response cap, and then each is asked for alone.
_MAX_UNION = 60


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
            for at in range(0, len(best_members), _MAX_UNION):
                members = best_members[at : at + _MAX_UNION]
                vals = list(dict.fromkeys(parts_map[m][best_dim] for m in members))
                union_parts = list(parts)
                union_parts[best_dim] = "+".join(vals)
                groups.append((".".join(union_parts), members))
            used.update(best_members)
    return groups


def _dataset_hit(ds: DatasetInfo) -> SearchHit:
    return SearchHit(
        kind="dataset",
        provider=ds.provider,
        id=f"{ds.provider}:{ds.dataset_id}",
        title=ds.name,
        dataset=ds.dataset_id,
    )


# Codes in everyday or EU use for countries that ISO 3166 lists under another code.
_COUNTRY_CODE_ALIASES = {"UK": "GB", "EL": "GR"}
# (latest, value at as_of, value at compare_to, fetched_at, stale, history, fallback)
_Points = tuple[
    Observation | None, Observation | None, Observation | None, str, bool, str | None, str | None
]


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
    """Synchronous access to central bank and official economic data."""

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
        self._max_age_days: dict[str, int] = {}
        self._curated: list[tuple[SearchHit, tuple[str, ...]]] = []
        self._headline = set(_HEADLINE_SERIES)
        for key, prov in self._providers.items():
            for seed, hit in zip(prov.config.seed_series, prov.seed_hits(), strict=True):
                self._max_age_days[seed.series_id(key)] = seed.max_age_days
                if seed.headline:
                    self._headline.add(seed.series_id(key))
                words = f"{seed.match or hit.title} {seed.keywords}"
                # "Monthly unemployment" is a monthly series; "monthly inflation" is a change
                # on the month, which a year-on-year title must not claim to be.
                if not _HORIZON_RE.search(hit.title):
                    words += f" {_FREQUENCY_WORDS.get(seed.frequency, '')}"
                self._curated.append((hit, tokenize(words)))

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
            ds_count, synced_at, expired = self._cache.catalog_sync_info(key)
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
                    catalog_expired=synced_at is not None and expired,
                )
            )
        return out

    def sync_catalog(self, provider: str) -> tuple[int, str]:
        """Fetch and index a provider's full dataset catalog into local SQLite FTS5."""
        prov = self._get_provider(provider)
        datasets = prov.list_dataflows()
        synced_at = self._cache.put_catalog(prov.config.key, datasets)
        return len(datasets), synced_at

    def refresh_expired_catalogs(self) -> dict[str, str]:
        """Re-sync every catalog that was synced before and has passed its TTL.

        Returns `{provider: outcome}`. A failure leaves the previous catalog in place.
        """
        outcomes: dict[str, str] = {}
        for key in self._providers:
            _, synced_at, expired = self._cache.catalog_sync_info(key)
            if synced_at is None or not expired:
                continue
            try:
                count, _ = self.sync_catalog(key)
                outcomes[key] = f"{count} datasets"
            except CentralBankError as exc:
                outcomes[key] = exc.code.value
        return outcomes

    def search(
        self,
        query: str,
        *,
        provider: str | None = None,
        limit: int = 15,
    ) -> list[SearchHit]:
        """Search curated series and synced dataset names in plain English.

        Synonyms and country names are understood, plurals are folded, and hits are ranked by how
        much of the query they cover. An exact or prefix series ID always comes first.
        """
        if not isinstance(query, str) or not query.strip():
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "query must be a non-empty string.")
        if limit < 1 or limit > 50:
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "limit must be between 1 and 50.")

        prov_key = self._get_provider(provider).config.key if provider is not None else None
        curated = [c for c in self._curated if prov_key is None or c[0].provider == prov_key]
        prefix = query.strip().lower()
        if ":" in prefix or prefix in self._providers:
            by_id = [hit for hit, _ in curated if hit.id.lower().startswith(prefix)]
            if by_id:
                return by_id[:limit]
            # An uncurated series ID still identifies its dataset.
            ds_provider, _, rest = query.strip().partition(":")
            ds_provider = ds_provider.lower()
            if ds_provider in self._providers:
                if prov_key is not None and ds_provider != prov_key:
                    return []
                known = self._cache.get_dataset(ds_provider, rest.split(":", 1)[0])
                if known is not None:
                    return [_dataset_hit(known)]

        groups = parse_query(query)
        if not any(g.alternatives for g in groups):
            return []

        # Sort key: best coverage, then curated series, then the euro area when no country was
        # asked for, then headline indicators, then the most specific title.
        any_country = not any(g.kind == "country" for g in groups)
        ranked: list[tuple[tuple[float, int, int, int, int, int, str], SearchHit]] = []
        for hit, tokens in curated:
            points, missing = score(groups, tokens, multi_country=False)
            other_way = reversed_pair(query, hit.title)
            if other_way is not None:
                points, missing = points - 0.05, (*missing, other_way)
            if points >= _MIN_SEARCH_SCORE:
                hit = replace(hit, not_covered=missing)
                headline = 0 if hit.id in self._headline else 1
                elsewhere = int(any_country and bool(countries_in(tokens) - {"EA"}))
                original = 0 if hit.provider == "ecb" else 1  # others republish euro reference data
                ranked.append(
                    (
                        (-round(points, 3), 0, elsewhere, headline, original, len(tokens), hit.id),
                        hit,
                    )
                )

        seen: set[tuple[str, str]] = set()
        for require_all in (True, False):
            if not require_all and (len(groups) < 2 or len(ranked) >= limit):
                break
            for ds, _rank in self._cache.search_datasets(
                fts_expression(groups, require_all=require_all),
                provider=prov_key,
                limit=_CATALOG_CANDIDATES,
            ):
                if ds.provider not in self._providers or (ds.provider, ds.dataset_id) in seen:
                    continue
                seen.add((ds.provider, ds.dataset_id))
                tokens = tokenize(f"{ds.name} {ds.description} {ds.dataset_id}")
                points, missing = score(
                    groups, tokens, multi_country=self._providers[ds.provider].config.multi_country
                )
                if points < _MIN_SEARCH_SCORE:
                    continue
                hit = replace(_dataset_hit(ds), not_covered=missing)
                points = min(points, _BEST_DATASET_SCORE)
                ranked.append(((-round(points, 3), 1, 0, 1, 1, len(tokens), hit.id), hit))
        ranked.sort(key=lambda item: item[0])
        kept = ranked[:limit]
        # A broad query matches dozens of curated series; still show the datasets behind them.
        reserved = limit // 5 - sum(hit.kind == "dataset" for _, hit in kept)
        overflow = [item for item in ranked[limit:] if item[1].kind == "dataset"][
            : max(0, reserved)
        ]
        return [hit for _, hit in kept[: limit - len(overflow)] + overflow]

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

        if prov.config.live_paginated_schema:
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

    def _assess(self, series: SeriesData) -> SeriesData:
        """Attach age and freshness, using the newest value already recorded on the series."""
        latest = series.latest_date
        max_age = self._max_age_days.get(series.series_id, default_max_age_days(series.frequency))
        age, freshness = classify_freshness(latest, self._clock().date(), max_age)
        return replace(series, age_days=age, freshness=freshness)

    def _stamp(self, fetched: SeriesData, *, open_ended: bool = True) -> SeriesData:
        """Finish a series fresh from upstream: fetch time, newest value, freshness.

        A window that ends in the past (`open_ended=False`) cannot show how recent the series is.
        """
        if not open_ended:
            return replace(fetched, fetched_at=self._clock().isoformat(), stale=False)
        newest = next((o for o in reversed(fetched.observations) if o.value is not None), None)
        return self._assess(
            replace(
                fetched,
                fetched_at=self._clock().isoformat(),
                stale=False,
                latest_period=newest.period if newest else None,
                latest_date=newest.date if newest else None,
                latest_value=newest.value if newest else None,
            )
        )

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
            cached_series = self._assess(cached_series)
            if not refresh and not is_expired:
                if metrics is not None:
                    metrics.record_cache_hit()
                return self._require_history(cached_series, end_dt)
        else:
            cached_series, last_mod, cached_etag, is_expired = None, None, None, True

        if metrics is not None:
            metrics.record_cache_miss()

        try:
            ims = None if refresh else last_mod
            inm = None if refresh else cached_etag
            with (
                quick_fail(_STALE_FALLBACK_TIMEOUT_SECONDS)
                if cached_series is not None and not refresh
                else nullcontext()
            ):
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
            stamped = self._store(fetched, new_last_mod, new_etag)
            return self._require_history(
                _slice_series(stamped, start=start_dt, end=end_dt, last_n=last_n), end_dt
            )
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
                stamped = self._stamp(bounded[0], open_ended=end_dt is None)
                return _slice_series(stamped, start=start_dt, end=end_dt, last_n=last_n)
            if cached_series is not None and not refresh and exc.code in _TRANSIENT_CODES:
                if metrics is not None:
                    metrics.record_stale_served()
                return self._require_history(replace(cached_series, stale=True), end_dt)
            raise

    def _require_history(self, series: SeriesData, end: datetime.date | None) -> SeriesData:
        """Refuse to answer "no values" for dates a shortened copy does not reach."""
        if series.observations or end is None or PARTIAL_HISTORY not in series.attributes:
            return series
        whole = self._cache.get_series(series.series_id)
        first = whole[0].observations[0].date if whole and whole[0].observations else None
        if first is None or end >= first:
            return series
        raise CentralBankError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"{series.series_id} currently reaches back only to {first} "
            f"({series.attributes[PARTIAL_HISTORY]}); try again later for earlier dates.",
        )

    def _store(
        self, fetched: SeriesData, last_modified: str | None = None, etag: str | None = None
    ) -> SeriesData:
        """Stamp and cache a full series; a shortened one only updates what it covers."""
        stamped = self._stamp(fetched)
        if "fallback" in stamped.attributes:
            # Alternate publications have different metadata or omit unchanged days.
            # Keep the primary cache intact and never regress to an older publication.
            cached = self._cache.get_series(stamped.series_id, last_n=1)
            latest = cached[0].latest_date if cached else None
            if latest and stamped.latest_date and latest > stamped.latest_date:
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE, "Alternate publication trails cached data."
                )
            return stamped
        partial = PARTIAL_HISTORY in stamped.attributes
        if partial and not stamped.observations:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Upstream returned no recent observations for {stamped.series_id}.",
            )
        self._cache.put_series(
            stamped, last_modified_header=last_modified, etag_header=etag, keep_older=partial
        )
        if partial:
            merged = self._cache.get_series(stamped.series_id)
            if merged is not None:
                return self._assess(merged[0])
        return stamped

    def get_many(
        self,
        series_ids: Sequence[str],
        *,
        start: str | datetime.date | None = None,
        end: str | datetime.date | None = None,
        last_n: int | None = None,
        refresh: bool = False,
    ) -> dict[str, SeriesData | CentralBankError]:
        """Fetch several exact series; one failing series never fails the others.

        Series of one dataset that differ in a single dimension share one upstream request. When
        that request fails because the provider is slow or down, its members fall back to cached
        copies at once instead of each repeating the failing call.
        """
        ids = list(dict.fromkeys(series_ids))
        results: dict[str, SeriesData | CentralBankError] = {}
        if len(ids) >= 2:
            results.update(
                self._fetch_unions(ids, start=start, end=end, last_n=last_n, refresh=refresh)
            )

        def _one(raw_id: str) -> SeriesData | CentralBankError:
            try:
                return self.get_series(raw_id, start=start, end=end, last_n=last_n, refresh=refresh)
            except CentralBankError as exc:
                return exc

        rest = [i for i in ids if i not in results]
        if len(rest) == 1:
            results[rest[0]] = _one(rest[0])
        elif rest:
            with ThreadPoolExecutor(max_workers=min(_MAX_CONCURRENT_WORKERS, len(rest))) as pool:
                results.update(zip(rest, map_with_context(pool, _one, rest), strict=True))
        return results

    def _fetch_unions(
        self,
        series_ids: Sequence[str],
        *,
        start: str | datetime.date | None,
        end: str | datetime.date | None,
        last_n: int | None,
        refresh: bool,
    ) -> dict[str, SeriesData | CentralBankError]:
        """Answer uncached same-dataset SDMX keys with one '+' request per dataset group.

        Series missing from the result still need an individual request.
        """
        try:
            start_dt = parse_iso_date(start, field_name="start") if start is not None else None
            end_dt = parse_iso_date(end, field_name="end") if end is not None else None
        except CentralBankError:
            return {}  # get_series reports the invalid argument for each series
        if (start_dt is not None and end_dt is not None and start_dt > end_dt) or (
            last_n is not None and last_n < 1
        ):
            return {}

        cold: dict[tuple[str, str], dict[str, tuple[str, SeriesID, bool]]] = {}
        for raw_id in series_ids:
            try:
                sid = SeriesID.parse(raw_id)
                prov = self._get_provider(sid.provider)
            except CentralBankError:
                continue
            if not (prov.config.has_key_col or prov.config.key_layout):
                continue
            if not hasattr(prov, "fetch_series_union"):
                continue
            cached = self._cache.get_series(str(sid), last_n=1)
            if cached is not None and not cached[3] and not refresh:
                continue
            cold.setdefault((sid.provider, sid.dataset), {})[sid.key] = (
                raw_id,
                sid,
                cached is not None,
            )

        tasks = [
            (prov_key, ds_id, union_key, [by_key[k] for k in member_keys])
            for (prov_key, ds_id), by_key in cold.items()
            for union_key, member_keys in _group_single_dim_unions(list(by_key))
        ]

        def _run(
            task: tuple[str, str, str, list[tuple[str, SeriesID, bool]]],
        ) -> dict[str, SeriesData | CentralBankError]:
            prov_key, ds_id, union_key, members = task
            fetch_union: Callable[..., tuple[dict[str, SeriesData], str | None, str | None]] = (
                getattr(self._providers[prov_key], "fetch_series_union")  # noqa: B009
            )
            have_fallback = not refresh and all(is_cached for _, _, is_cached in members)
            try:
                with (
                    quick_fail(_STALE_FALLBACK_TIMEOUT_SECONDS) if have_fallback else nullcontext()
                ):
                    by_key, _, _ = fetch_union(ds_id, union_key)
            except CentralBankError as exc:
                if exc.code not in _TRANSIENT_CODES:
                    return {}  # one bad key fails the batch; ask for each series separately
                return {
                    raw_id: self._stale_copy(sid, exc, start_dt, end_dt, last_n, refresh)
                    for raw_id, sid, _ in members
                }
            out: dict[str, SeriesData | CentralBankError] = {}
            metrics = current_metrics()
            for raw_id, sid, _ in members:
                item = by_key.get(sid.key)
                if item is None:
                    continue
                if metrics is not None:
                    metrics.record_cache_miss()
                # A validator for the batch URL says nothing about the single-series URL.
                try:
                    stamped = self._store(item)
                except CentralBankError as exc:
                    if exc.code not in _TRANSIENT_CODES:
                        raise
                    out[raw_id] = self._stale_copy(sid, exc, start_dt, end_dt, last_n, refresh)
                    continue
                out[raw_id] = _slice_series(stamped, start=start_dt, end=end_dt, last_n=last_n)
            return out

        merged: dict[str, SeriesData | CentralBankError] = {}
        if len(tasks) == 1:
            merged.update(_run(tasks[0]))
        elif tasks:
            with ThreadPoolExecutor(max_workers=min(_MAX_CONCURRENT_WORKERS, len(tasks))) as pool:
                for chunk in map_with_context(pool, _run, tasks):
                    merged.update(chunk)
        return merged

    def _stale_copy(
        self,
        sid: SeriesID,
        error: CentralBankError,
        start: datetime.date | None,
        end: datetime.date | None,
        last_n: int | None,
        refresh: bool,
    ) -> SeriesData | CentralBankError:
        """Return the expired cached copy marked stale, or the upstream error without one."""
        cached = self._cache.get_series(str(sid), start=start, end=end, last_n=last_n)
        if cached is None or refresh:
            return error
        metrics = current_metrics()
        if metrics is not None:
            metrics.record_stale_served()
        try:
            return self._require_history(replace(self._assess(cached[0]), stale=True), end)
        except CentralBankError as exc:
            return exc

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
        found = prov.select_series(
            dataset.strip(),
            key_pattern.strip(),
            start=start_dt,
            end=end_dt,
            last_n=last_n,
        )
        return [self._stamp(series, open_ended=end_dt is None) for series in found]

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
        self._store(fetched, new_last_mod, new_etag)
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
        requested: tuple[str, ...] = ()
        if countries is None:
            selected = [
                member
                for member in ind_def.members
                if member.default_member
                and (wanted is None or member.provider in wanted)
                and member.provider in self._providers
            ]
        else:
            codes = [c.strip().upper() for c in countries if c.strip()]
            norm_countries = {_COUNTRY_CODE_ALIASES.get(c, c) for c in codes}
            include_all = bool({"ALL", "*"} & norm_countries)
            requested = tuple(
                dict.fromkeys(
                    _COUNTRY_CODE_ALIASES.get(c, c) for c in codes if c not in {"ALL", "*"}
                )
            )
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

        # Read comparison points together and close the snapshot before fetching cold members.
        points: dict[str, _Points] = {}
        errors: dict[str, CentralBankError] = {}
        cached_points = (
            {}
            if refresh
            else self._cache.get_series_points_many(
                [m.series_id for m in selected], as_of=as_of_dt, compare_to=compare_to_dt
            )
        )
        for member in selected:
            cached = cached_points.get(member.series_id)
            if cached is not None and not cached[4]:
                fetched_at, latest, aligned, earlier, _, partial = cached
                points[member.series_id] = (
                    latest,
                    aligned,
                    earlier,
                    fetched_at,
                    False,
                    partial,
                    None,
                )
                metrics = current_metrics()
                if metrics is not None:
                    metrics.record_cache_hit()
        cold = [m.series_id for m in selected if m.series_id not in points]
        if cold:
            for sid, result in self.get_many(cold, refresh=refresh).items():
                if isinstance(result, CentralBankError):
                    errors[sid] = result
                    continue
                obs = result.observations
                points[sid] = (
                    next((o for o in reversed(obs) if o.value is not None), None),
                    align_as_of(obs, as_of_dt),
                    align_as_of(obs, compare_to_dt) if compare_to_dt is not None else None,
                    result.fetched_at,
                    result.stale,
                    result.attributes.get(PARTIAL_HISTORY),
                    result.attributes.get("fallback"),
                )

        entries = [
            self._compare_error(m, errors[m.series_id])
            if m.series_id in errors
            else self._compare_entry(m, points[m.series_id], as_of_dt, compare_to_dt)
            for m in selected
        ]

        return IndicatorComparison(
            indicator=ind_def.key,
            name=ind_def.name,
            unit=ind_def.unit,
            description=ind_def.description,
            as_of=as_of_dt.isoformat(),
            compare_to=compare_to_dt.isoformat() if compare_to_dt is not None else None,
            step_fill=ind_def.step_fill,
            entries=tuple(entries),
            not_covered=(
                *(c for c in requested if c not in {m.country.upper() for m in selected}),
                *sorted((wanted or set()) - {m.provider for m in selected}),
            ),
        )

    @staticmethod
    def _compare_error(member: IndicatorMember, exc: CentralBankError) -> IndicatorComparisonEntry:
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

    def _compare_entry(
        self,
        member: IndicatorMember,
        found: _Points,
        as_of: datetime.date,
        compare_to: datetime.date | None,
    ) -> IndicatorComparisonEntry:
        """Build one row, withholding a value whose series had already ended by the date."""
        latest, aligned, earlier, fetched_at, stale, partial, fallback = found
        max_age = self._max_age_days.get(member.series_id, default_max_age_days(member.frequency))
        if aligned is not None and not within_carry_limit(aligned, as_of, max_age):
            aligned = None
        if (
            earlier is not None
            and compare_to is not None
            and not within_carry_limit(earlier, compare_to, max_age)
        ):
            earlier = None
        change = (
            round(aligned.value - earlier.value, 6)
            if aligned is not None
            and aligned.value is not None
            and earlier is not None
            and earlier.value is not None
            else None
        )
        age, freshness = classify_freshness(
            latest.date if latest else None, self._clock().date(), max_age
        )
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
            compare_to_period=earlier.period if earlier else None,
            compare_to_value=earlier.value if earlier else None,
            change=change,
            latest_period=latest.period if latest else None,
            latest_value=latest.value if latest else None,
            fetched_at=fetched_at,
            stale=stale,
            age_days=age,
            freshness=freshness,
            history=partial,
            fallback=fallback,
        )

    def status(self, *, check: bool = False) -> list[ProviderStatus]:
        """Return provider status; when check=True, run each provider's canary series check."""
        statuses = self.list_providers()
        if not check:
            return statuses

        def _check_one(st: ProviderStatus) -> ProviderStatus:
            prov = self._providers[st.provider]
            res: SeriesData | None = None
            try:
                res = self.get_series(prov.config.canary_series_id, last_n=1, refresh=True)
            except CentralBankError:
                pass
            b_open, b_ra = self._transport.breaker_status(st.provider)
            return replace(
                st,
                breaker_open=b_open,
                breaker_retry_after_seconds=b_ra,
                # Reachable is not enough: the canary must also carry recent data.
                canary_ok=res is not None and res.freshness == "current",
                canary_age_days=res.age_days if res else None,
                canary_freshness=res.freshness if res else None,
            )

        if len(statuses) <= 1:
            return [_check_one(st) for st in statuses]
        workers = min(_MAX_CONCURRENT_WORKERS, len(statuses))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            return map_with_context(pool, _check_one, statuses)
