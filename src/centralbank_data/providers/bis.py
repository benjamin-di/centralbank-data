"""BIS SDMX, with the publisher's column CSV archives for curated series during outages."""

from __future__ import annotations

import csv
import datetime
import io
import math
import zipfile
import zlib
from itertools import product

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import (
    Observation,
    SeriesData,
    SeriesID,
    infer_frequency,
    normalize_period,
)
from centralbank_data.providers.base import ProviderConfig, SeedSeriesDef
from centralbank_data.providers.ecb import EcbProvider
from centralbank_data.transport import MAX_RESPONSE_BYTES, Transport

# The exchange-rate archive exceeds the decoded byte cap.
_ARCHIVES = {"WS_CBPOL", "WS_SPP", "WS_TC", "WS_LONG_CPI"}


class BisProvider(EcbProvider):
    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        super().__init__(config, transport)
        self._transport = transport
        self._seeds = {(s.dataset, s.key): s for s in config.seed_series}

    def fetch_series(
        self, series_id: SeriesID, *, if_modified_since: str | None = None, etag: str | None = None
    ) -> tuple[SeriesData | None, str | None, str | None]:
        try:
            return super().fetch_series(series_id, if_modified_since=if_modified_since, etag=etag)
        except CentralBankError as exc:
            found = self._bulk(series_id.dataset, series_id.key, exc)
            return found[series_id.key], None, None

    def fetch_series_union(
        self, dataset: str, union_key: str
    ) -> tuple[dict[str, SeriesData], str | None, str | None]:
        try:
            return super().fetch_series_union(dataset, union_key)
        except CentralBankError as exc:
            return self._bulk(dataset, union_key, exc), None, None

    def _bulk(self, dataset: str, key: str, error: CentralBankError) -> dict[str, SeriesData]:
        if error.code != ErrorCode.PROVIDER_UNAVAILABLE or dataset not in _ARCHIVES:
            raise error
        # Only single-dimension unions of known series have a verified unit and cadence.
        if sum("+" in part for part in key.split(".")) > 1:
            raise error
        wanted = {}
        for parts in product(*(part.split("+") for part in key.split("."))):
            seed = self._seeds.get((dataset, ".".join(parts)))
            if seed is None:
                raise error
            wanted[":".join(parts)] = seed
        host = self._config.fallback_host
        filename = f"{dataset}_csv_col"
        url = f"https://{host}/static/bulk/{filename}.zip"
        response = self._transport.get(url, provider="bis-bulk", allowed_hosts=frozenset({host}))
        if response.status_code != 200:
            raise error
        try:
            with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
                (member,) = archive.infolist()
                if (
                    member.filename != f"{filename}.csv"
                    or member.file_size > MAX_RESPONSE_BYTES
                    or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or member.flag_bits & 1
                ):
                    raise ValueError
                with (
                    archive.open(member) as file,
                    io.TextIOWrapper(file, encoding="utf-8-sig", newline="") as text,
                ):
                    return _read_bulk(text, wanted, url)
        except (
            ValueError,
            CentralBankError,
            StopIteration,
            csv.Error,
            zipfile.BadZipFile,
            zlib.error,
            EOFError,
            RuntimeError,
        ) as exc:
            raise error from exc


def _read_bulk(
    text: io.TextIOBase, wanted: dict[str, SeedSeriesDef], url: str
) -> dict[str, SeriesData]:
    rows = csv.reader(text, strict=True)
    header = next(rows)
    index = header.index("Series")
    now = datetime.datetime.now(datetime.UTC)
    found = {}
    for row in rows:
        if len(row) != len(header):
            raise ValueError
        seed = wanted.get(row[index])
        if seed is None:
            continue
        # BIS repeats the codes before each label and in the colon-separated Series field.
        parts = seed.key.split(".")
        if row[: 2 * len(parts) : 2] != parts or seed.key in found:
            raise ValueError
        if "UNIT_MULT" in header and row[header.index("UNIT_MULT")] != "0":
            raise ValueError
        observations: list[Observation] = []
        for date, raw in zip(header[index + 1 :], row[index + 1 :], strict=True):
            if raw in ("", "NaN", ".", ".."):
                continue
            if (infer_frequency(date) or "D") != seed.frequency:
                raise ValueError
            period, day = normalize_period(date, seed.frequency)
            value = float(raw)
            if not math.isfinite(value) or (observations and day <= observations[-1].date):
                raise ValueError
            observations.append(Observation(period, day, value))
        if (
            not observations
            or not 0 <= (now.date() - observations[-1].date).days <= seed.max_age_days
        ):
            continue
        found[seed.key] = SeriesData(
            series_id=seed.series_id("bis"),
            provider="bis",
            dataset=seed.dataset,
            key=seed.key,
            frequency=seed.frequency,
            unit=seed.unit,
            unit_multiplier=0,
            title=seed.title,
            source_url=url,
            fetched_at=now.isoformat(),
            last_updated=None,
            observations=tuple(observations),
            attributes={"fallback": "BIS bulk CSV"},
        )
    if not found:
        raise ValueError
    return found
