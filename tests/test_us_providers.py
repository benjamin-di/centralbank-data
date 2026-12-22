"""Federal Reserve packages and BEA files: scales, partial answers, and reading in parts."""

from __future__ import annotations

import datetime
import json
import re
from pathlib import Path

import httpx
import pytest

from centralbank_data.cache import PARTIAL_HISTORY, CacheStore
from centralbank_data.cli.main import main
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import Observation, SeriesData
from centralbank_data.providers.bea import _measure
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


def _cached(tmp_path: Path, *parts: tuple[bool, dict[int, float]]) -> CacheStore:
    """Store answers in order, each `(is shortened, value by year)`."""
    store = CacheStore(tmp_path)
    for partial, values in parts:
        store.put_series(
            SeriesData(
                series_id="fed:H6:M2.M",
                provider="fed",
                dataset="H6",
                key="M2.M",
                title="M2",
                frequency="A",
                unit="USD",
                unit_multiplier=9,
                source_url="",
                last_updated=None,
                fetched_at=datetime.datetime.now(datetime.UTC).isoformat(),
                observations=tuple(
                    Observation(str(y), datetime.date(y, 12, 31), v) for y, v in values.items()
                ),
                attributes={PARTIAL_HISTORY: "recent only"} if partial else {},
            ),
            keep_older=partial,
        )
    return store


@pytest.mark.parametrize(
    ("parts", "years", "partial"),
    [
        # An older fallback must not delete a newer value
        ([(False, {2020: 1, 2024: 1, 2025: 1}), (True, {2024: 2})], [2020, 2024, 2025], False),
        # History that ends before the fallback begins would leave a gap nobody could see
        ([(False, {2010: 1, 2011: 1}), (True, {2024: 2, 2025: 2})], [2024, 2025], True),
        ([(True, {2023: 1, 2024: 1}), (True, {2024: 2, 2025: 2})], [2023, 2024, 2025], True),
        ([(True, {2024: 1}), (False, {2020: 2, 2025: 2})], [2020, 2025], False),
    ],
)
def test_a_shortened_answer_never_loses_or_hides_values(
    tmp_path: Path, parts: list[tuple[bool, dict[int, float]]], years: list[int], partial: bool
) -> None:
    got = _cached(tmp_path, *parts).get_series("fed:H6:M2.M")
    assert got is not None
    assert [o.date.year for o in got[0].observations] == years
    assert (PARTIAL_HISTORY in got[0].attributes) is partial


def test_missing_history_is_said_everywhere(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression: a date before the shortened history gave an empty answer without a word."""

    def handler(request: httpx.Request) -> httpx.Response:
        full = request.url.params["lastobs"] == ""
        body = "" if full else MONEY.format(multiplier="1e+09")
        return httpx.Response(200, content=body.encode(), request=request)

    svc = _service(tmp_path, handler, "fed")
    for _ in ("fetched", "cached"):
        with pytest.raises(CentralBankError, match="reaches back only to 2026-09"):
            svc.get_series("fed:H6:M2.M", end="2000-01-01")
    later = datetime.datetime.now(datetime.UTC) + datetime.timedelta(minutes=11)
    svc._cache._clock = lambda: later  # the shortened copy has expired, and nothing better came
    with pytest.raises(CentralBankError, match="reaches back only to 2026-09"):
        svc.get_series("fed:H6:M2.M", end="2000-01-01")
    assert main(["fetch", "fed:H6:M2.M"], service=svc) == 0
    out = capsys.readouterr()
    assert "unit=billion US dollars" in out.out and "1000 observations only" in out.err
    assert main(["fetch", "fed:H6:M2.M", "--format", "json"], service=svc) == 0
    said = json.loads(capsys.readouterr().out)
    assert said["unit_label"] == "billion US dollars" and PARTIAL_HISTORY in said["attributes"]

    def rates(request: httpx.Request) -> httpx.Response:
        full = request.url.params["lastobs"] == ""
        body = "" if full else MONEY.replace("M2.M", "RIFLGFCY10_N.B").format(multiplier="1")
        body = body.replace("2026-09,", "2026-09-10,").replace("2026-10,", "2026-09-11,")
        return httpx.Response(200, content=body.encode(), request=request)

    svc = _service(tmp_path, rates, "fed")
    for _ in ("fetched", "cached"):
        entry = svc.compare_indicators(
            "gov_yield_10y", countries=["US"], as_of="1999-01-04", providers=["fed"]
        ).entries[0]
        assert entry.as_of_value is None and entry.history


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
        ("A000RC", "USD_SAAR", 6),
        ("A150RC", "PCH_SM", 0),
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


@pytest.mark.parametrize(
    ("entry", "freq", "title", "unit"),
    [
        ("A939RX|Gross domestic product|Ratio|Level|T70100:1", "Q",
         "Gross domestic product per capita (chained dollars)", "USD_CHAINED_SAAR"),
        ("A229RC|Current dollars|Ratio|Level|T20100:1|T70100:2", "A",
         "Disposable personal income per capita (current dollars)", "USD"),
        ("A1RC|GDP|Current Dollars (Period Rate)|Level|T80105:1", "Q",
         "GDP (Current Dollars (Period Rate), level)", "USD"),
        ("A2RX|Stocks|Chained Dollars|Level|T50806B:1", "Q",
         "Stocks (Chained Dollars, level)", "USD_CHAINED"),
        ("A3RL|GDP|Fisher Quantity Index|Percent change, annual rate|T10101:1", "Q",
         "GDP (Fisher Quantity Index, percent change, annual rate)", "PCCH_SAAR"),
        ("A3RL|GDP|Fisher Quantity Index|Percent change, annual rate|T10101:1", "A",
         "GDP (Fisher Quantity Index, percent change, annual rate)", "PCH_PRE"),
        # Listed among the inventories, but its quarters average to the year
        ("A015RC|Nonfarm|Current Dollars|Level|T10505:44|T50705B:19|T50805B:3", "Q",
         "Nonfarm (Current Dollars, level)", "USD_SAAR"),
        ("M31801|Budget receipts|Current Dollars|Level|T31800A:1", "Q",
         "Budget receipts (Current Dollars, level)", "USD"),
        ("A4RC|Saving rate|Ratio|Level|T20600:1", "M", "Saving rate (Ratio, level)", "Ratio"),
    ],
)  # fmt: skip
def test_a_dollar_series_states_its_basis(entry: str, freq: str, title: str, unit: str) -> None:
    """Regression: GDP per person was a "Ratio", and annual rates were plain dollars."""
    code, label, metric, calculation, *tables = entry.split("|")
    about = [label, metric, calculation, "0", "|".join(tables), code[-2:]]
    assert _measure(about, freq) == (title, unit)


@pytest.mark.parametrize("version", [{}, {"etag": 'W/"1"'}])
def test_a_file_without_an_exact_version_is_refused(
    tmp_path: Path, version: dict[str, str]
) -> None:
    """A weak tag allows byte differences, which once cut 15 years off a series."""

    def handler(request: httpx.Request) -> httpx.Response:
        headers = {"content-range": f"bytes 0-399/{len(FILE)}", **version}
        return httpx.Response(206, content=FILE[:400], headers=headers, request=request)

    with pytest.raises(CentralBankError, match="states no exact version"):
        _service(tmp_path, handler, "bea").get_series("bea:NIPAM:BPCCRO")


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
