"""US Bureau of Economic Analysis, national income and product accounts (keyless text files).

Every NIPA series of one frequency sits in a single file of up to 37 MB, sorted by series code.
Fetching it whole for one series would be wasteful, so the rows are found by bisection with HTTP
range requests: about a dozen reads of a few hundred bytes and one of a few pages.
"""

from __future__ import annotations

import csv
import datetime
import io
import re

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import (
    DatasetInfo,
    DimensionInfo,
    Observation,
    SearchHit,
    SeriesData,
    SeriesID,
    normalize_period,
    sanitize_text,
)
from centralbank_data.providers.base import ProviderConfig
from centralbank_data.transport import HttpResponse, Transport

_FILES = {
    "NIPAM": ("NipaDataM.txt", "M"),
    "NIPAQ": ("NipaDataQ.txt", "Q"),
    "NIPAA": ("NipaDataA.txt", "A"),
}
_REGISTER = "SeriesRegister.txt"
_CODE_RE = re.compile(r"[A-Z0-9_]{4,12}")
_PROBE_BYTES = 400  # several rows, so at least one is complete
_WINDOW_BYTES = 32_768  # more than the longest series: monthly since 1959


def _rows(text: str) -> list[list[str]]:
    return [r for r in csv.reader(io.StringIO(text)) if len(r) >= 3]


class BeaProvider:
    """US Bureau of Economic Analysis."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._transport = transport
        self._seeds = {f"{s.dataset}:{s.key}": s for s in config.seed_series}
        self._register: dict[str, list[str]] | None = None

    @property
    def config(self) -> ProviderConfig:
        return self._config

    def seed_hits(self) -> list[SearchHit]:
        return self._config.seed_hits()

    def list_dataflows(self) -> list[DatasetInfo]:
        return [
            DatasetInfo(self._config.key, dataset, "BEA", self._config.dataset_names[dataset])
            for dataset in _FILES
        ]

    def _get(self, name: str, headers: dict[str, str]) -> HttpResponse:
        return self._transport.get(
            f"{self._config.base_url.rstrip('/')}/{name}",
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers={"Accept-Encoding": "identity", **headers},
        )

    def _describe(self) -> dict[str, list[str]]:
        """Return the register of all series: label, metric, calculation, and scale by code."""
        if self._register is None:
            resp = self._get(_REGISTER, {})
            rows = _rows(resp.text()) if resp.status_code == 200 else []
            if not rows:
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE, "The BEA series register is unavailable."
                )
            self._register = {r[0]: r[1:] for r in rows if len(r) >= 5}
        return self._register

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        wanted = (code_filter or "").lower().split()
        found = [
            (code, sanitize_text(f"{about[0]} ({about[1]}, {about[2].lower()})"))
            for code, about in self._describe().items()
            if all(w in f"{code} {' '.join(about[:3])}".lower() for w in wanted)
            and not code.startswith("%")
        ]
        return [
            DimensionInfo(
                dimension_id="SERIES",
                position=1,
                name="NIPA series code (not every code exists at every frequency)",
                codelist_id="BEA_NIPA",
                codes=tuple(found[offset : offset + limit]),
                total_codes=len(found),
            )
        ], max(0, len(found) - offset - limit)

    def _read(self, name: str, start: int, length: int, tag: str | None) -> HttpResponse:
        """Read part of a file, refusing to mix two editions of it."""
        headers = {"Range": f"bytes={start}-{start + length - 1}"}
        if tag:
            headers["If-Range"] = tag
        resp = self._get(name, headers)
        if resp.status_code != 206:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"The BEA file {name} could not be read in parts (HTTP {resp.status_code}); "
                "it may have just been updated.",
            )
        return resp

    def _find(self, name: str, code: str, size: int, tag: str | None) -> list[list[str]]:
        low, high = 0, size
        while high - low > _WINDOW_BYTES:
            middle = (low + high) // 2
            lines = self._read(name, middle, _PROBE_BYTES, tag).text().splitlines()
            # The first line is probably cut; the second starts at a series code.
            seen = lines[1].split(",", 1)[0] if len(lines) > 2 else ""
            if not seen:
                break
            if seen < code:
                low = middle
            else:
                high = middle
        length = high - low + _WINDOW_BYTES
        lines = self._read(name, low, length, tag).text().splitlines()
        return [r for r in _rows("\n".join(lines)) if r[0] == code]

    def fetch_series(
        self,
        series_id: SeriesID,
        *,
        if_modified_since: str | None = None,
        etag: str | None = None,
    ) -> tuple[SeriesData | None, str | None, str | None]:
        code = series_id.key
        if series_id.dataset not in _FILES or not _CODE_RE.fullmatch(code):
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"BEA series look like 'bea:NIPAM:BPCCRO' with dataset {sorted(_FILES)}; "
                f"got {str(series_id)!r}.",
            )
        name, freq = _FILES[series_id.dataset]
        first = {"Range": f"bytes=0-{_PROBE_BYTES - 1}"}
        resp = self._get(name, {**first, "If-None-Match": etag} if etag else first)
        if resp.status_code == 304:
            return None, resp.headers.get("last-modified", if_modified_since), etag
        total = re.fullmatch(r"bytes \d+-\d+/(\d+)", resp.headers.get("content-range", ""))
        if resp.status_code != 206 or total is None:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"The BEA file {name} cannot be read in parts (HTTP {resp.status_code}).",
            )
        tag = resp.headers.get("etag")
        modified = resp.headers.get("last-modified")
        rows = self._find(name, code, int(total.group(1)), tag)
        if not rows:
            raise CentralBankError(
                ErrorCode.NOT_FOUND, f"The BEA publishes no {code!r} in {series_id.dataset}."
            )
        seed = self._seeds.get(f"{series_id.dataset}:{code}")
        if seed is not None:
            title, unit, multiplier = seed.title, seed.unit, seed.multiplier
        else:
            about = self._describe().get(code)
            if about is None:
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE, f"The BEA does not describe {code!r}."
                )
            title = sanitize_text(f"{about[0]} ({about[1]}, {about[2].lower()})")
            unit = "PCCH" if about[2].startswith("Percent change") else about[1]
            if about[1] in {"Current Dollars", "Chained Dollars"} and unit != "PCCH":
                unit = "USD"
            multiplier = -int(about[3])  # "-6": values are in millions
        observations = []
        for row in rows:
            period = row[1].replace("M", "-").replace("Q", "-Q")
            canonical, date = normalize_period(period, freq)
            try:
                value: float | None = float(row[2].replace(",", ""))
            except ValueError:
                value = None
            observations.append(Observation(canonical, date, value))
        observations.sort(key=lambda o: o.date)
        series = SeriesData(
            series_id=str(series_id),
            provider=self._config.key,
            dataset=series_id.dataset,
            key=code,
            title=title,
            frequency=freq,
            unit=unit,
            unit_multiplier=multiplier,
            source_url=self._config.source_url(series_id.dataset, code),
            last_updated=modified,
            fetched_at=datetime.datetime.now(datetime.UTC).isoformat(),
            observations=tuple(observations),
        )
        return series, modified, tag

    def select_series(
        self,
        dataset: str,
        key_pattern: str,
        *,
        start: datetime.date | None = None,
        end: datetime.date | None = None,
        last_n: int | None = None,
    ) -> list[SeriesData]:
        raise CentralBankError(
            ErrorCode.INVALID_ARGUMENT, "The BEA files do not support wildcard select()."
        )
