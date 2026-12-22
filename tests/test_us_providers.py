"""Federal Reserve packages and BEA files: scales, partial answers, and reading in parts."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from centralbank_data.cache import PARTIAL_HISTORY
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.service import CentralBankService
from centralbank_data.transport import Transport


def _service(tmp_path: Path, handler: object, provider: str) -> CentralBankService:
    transport = Transport(
        min_interval_seconds=0.0,
        sleeper=lambda _s: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),  # type: ignore[arg-type]
    )
    return CentralBankService(cache_dir=tmp_path, enabled_providers=[provider], transport=transport)


# --- Federal Reserve --------------------------------------------------------------------------

MONEY = (
    '"Series Description","M1; Seasonally adjusted","M2; Seasonally adjusted"\n'
    '"Unit:","Currency","Currency"\n"Multiplier:","1e+09","{multiplier}"\n"Currency:","USD","USD"\n'
    '"Unique Identifier: ","H6/H6_M1/M1.M","H6/H6_M2/M2.M"\n"Time Period","M1.M","M2.M"\n'
    "2026-09,20000.1,ND\n2026-10,20166.9,23532.8\n"
)


def test_a_package_gives_each_column_its_own_unit_and_scale(tmp_path: Path) -> None:
    body = MONEY.format(multiplier="1e+09")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body.encode(), request=request)

    series = _service(tmp_path, handler, "fed").get_series("fed:H6:M2.M")
    assert [(o.period, o.value) for o in series.observations] == [
        ("2026-09", None),
        ("2026-10", 23532.8),
    ]
    assert series.unit_label == "billion US dollars" and PARTIAL_HISTORY not in series.attributes


def test_an_unprepared_table_is_replaced_by_the_recent_one_without_losing_history(
    tmp_path: Path,
) -> None:
    """Asked for the first time, the Fed sends an empty page and prepares the table meanwhile."""
    ready = False
    old = "1959-01,1.0,286.6\n"

    def handler(request: httpx.Request) -> httpx.Response:
        full = request.url.params["lastobs"] == ""
        body = (
            "" if full and not ready else MONEY.format(multiplier="1e+09") + (old if full else "")
        )
        return httpx.Response(200, content=body.encode(), request=request)

    svc = _service(tmp_path, handler, "fed")
    first = svc.get_series("fed:H6:M2.M")
    assert first.latest_value == 23532.8 and PARTIAL_HISTORY in first.attributes
    ready = True
    assert svc.get_series("fed:H6:M2.M", refresh=True).observations[0].period == "1959-01"
    ready = False
    again = svc.get_series("fed:H6:M2.M", refresh=True)
    assert again.observations[0].period == "1959-01" and PARTIAL_HISTORY not in again.attributes


@pytest.mark.parametrize(
    ("series_id", "body", "code"),
    [
        ("fed:H6:M2.M", "", ErrorCode.PROVIDER_UNAVAILABLE),
        ("fed:H6:M2.M", MONEY.format(multiplier="lots"), ErrorCode.PROVIDER_UNAVAILABLE),
        ("fed:H6:M9.M", MONEY.format(multiplier="1"), ErrorCode.NOT_FOUND),
        ("fed:Z9:M2.M", "", ErrorCode.NOT_FOUND),
    ],
)
def test_the_fed_never_guesses(tmp_path: Path, series_id: str, body: str, code: ErrorCode) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body.encode(), request=request)

    with pytest.raises(CentralBankError) as err:
        _service(tmp_path, handler, "fed").get_series(series_id)
    assert err.value.code == code


# --- BEA --------------------------------------------------------------------------------------


def _file() -> bytes:
    """Build a file the size of several windows, sorted by code like the real one."""
    codes = sorted({f"A{n:03d}RC" for n in range(300)} | {"BPCCRO", "ZZZZRC"})
    lines = ["%SeriesCode,Period,Value"]
    for place, code in enumerate(codes):
        for year in range(1990, 2027):
            for month in range(1, 13):
                if (year, month) <= (2026, 10):
                    lines.append(f'{code},{year}M{month:02d},"{place + 1},{month:03d}.5"')
    return "\r\n".join(lines).encode()


FILE = _file()
REGISTER = (
    "%SeriesCode,SeriesLabel,MetricName,CalculationType,DefaultScale,TableId:LineNo,Parents\n"
    'A000RC,"First","Current Dollars","Level",-6,T1:1,NONE\n'
    'A150RC,"Middle","Fisher Price Index","Percent change, year ago",0,T1:2,NONE\n'
    'ZZZZRC,"Last","Fisher Price Index","Level",0,T1:3,NONE\n'
)


def _bea(seen: list[httpx.Request], etags: list[str]) -> object:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("SeriesRegister.txt"):
            return httpx.Response(200, content=REGISTER.encode(), request=request)
        tag = etags[min(len(seen), len(etags)) - 1]
        if request.headers.get("if-none-match") == tag:
            return httpx.Response(304, request=request)
        if request.headers.get("if-range", tag) != tag:
            return httpx.Response(200, content=b"whole file", request=request)
        wanted = re.fullmatch(r"bytes=(\d+)-(\d+)", request.headers["range"])
        assert wanted is not None
        start, end = int(wanted.group(1)), min(int(wanted.group(2)), len(FILE) - 1)
        headers = {"content-range": f"bytes {start}-{end}/{len(FILE)}", "etag": tag}
        return httpx.Response(206, content=FILE[start : end + 1], headers=headers, request=request)

    return handler


@pytest.mark.parametrize(
    ("code", "unit", "multiplier"),
    [
        ("A000RC", "USD", 6),
        ("A150RC", "PCCH", 0),
        ("BPCCRO", "PCCH", 0),
        ("ZZZZRC", "Fisher Price Index", 0),
    ],
)
def test_a_series_is_read_completely_wherever_it_lies(
    tmp_path: Path, code: str, unit: str, multiplier: int
) -> None:
    seen: list[httpx.Request] = []
    series = _service(tmp_path, _bea(seen, ['"1"']), "bea").get_series(f"bea:NIPAM:{code}")
    assert len(series.observations) == 36 * 12 + 10
    assert (series.observations[0].period, series.latest_period) == ("1990-01", "2026-10")
    assert series.latest_value is not None and series.latest_value % 1000 == 10.5
    assert (series.unit, series.unit_multiplier) == (unit, multiplier)
    assert len(seen) < 15 and all("range" in r.headers or "Register" in r.url.path for r in seen)


def test_an_unchanged_file_costs_one_small_request(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    svc = _service(tmp_path, _bea(seen, ['"1"']), "bea")
    svc.get_series("bea:NIPAM:BPCCRO")
    seen.clear()
    assert svc.revalidate_series("bea:NIPAM:BPCCRO") == "304" and len(seen) == 1


def test_a_file_replaced_while_reading_is_not_mixed(tmp_path: Path) -> None:
    svc = _service(tmp_path, _bea([], ['"1"', '"1"', '"1"', '"2"']), "bea")
    with pytest.raises(CentralBankError) as err:
        svc.get_series("bea:NIPAM:BPCCRO")
    assert err.value.code == ErrorCode.PROVIDER_UNAVAILABLE


@pytest.mark.parametrize(
    ("series_id", "code"),
    [
        ("bea:NIPAM:AAAAAA", ErrorCode.NOT_FOUND),
        ("bea:NOPE:BPCCRO", ErrorCode.INVALID_ARGUMENT),
        ("bea:NIPAM:../x", ErrorCode.INVALID_ARGUMENT),
    ],
)
def test_bea_refusals(tmp_path: Path, series_id: str, code: ErrorCode) -> None:
    with pytest.raises(CentralBankError) as err:
        _service(tmp_path, _bea([], ['"1"']), "bea").get_series(series_id)
    assert err.value.code == code
