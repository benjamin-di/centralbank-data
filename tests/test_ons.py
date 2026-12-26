"""UK Office for National Statistics: identity, periods, units, discovery, and refusals."""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import httpx
import pytest

from centralbank_data.cli.main import main
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.service import CentralBankService
from centralbank_data.transport import Transport

LABOUR = "/employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms"
PRICES = "/economy/inflationandpriceindices/timeseries/l7fp/mm23"


def _document(cdid: str, dataset: str, **changes: Any) -> dict[str, Any]:
    months = [
        {"date": "2026 AUG", "value": "4.6", "label": "2026 AUG"},
        {"date": "2026 SEP", "value": "", "label": "2026 SEP"},
    ]
    about = {"cdid": cdid, "datasetId": dataset, "title": "A series", "unit": "%", "preUnit": ""}
    return {
        "years": [{"date": "2025", "value": "4.9", "label": "2025"}],
        "quarters": [{"date": "2026 Q3", "value": "4.5", "label": "2026 Q3"}],
        "months": months,
        "description": {**about, "releaseDate": "2026-12-15T00:00:00.000Z"},
        **changes,
    }


def _service(
    tmp_path: Path, answers: dict[str, Any], seen: list[httpx.Request] | None = None
) -> CentralBankService:
    """`answers` maps an ONS address (or "search") to a document, or to an HTTP status."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        search = request.url.path.endswith("/search")
        answer = answers.get("search" if search else request.url.params["uri"], 404)
        if isinstance(answer, int):
            return httpx.Response(answer, request=request)
        body = answer if isinstance(answer, str) else json.dumps(answer)
        return httpx.Response(200, content=body.encode(), request=request)

    transport = Transport(
        min_interval_seconds=0.0,
        sleeper=lambda _s: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return CentralBankService(cache_dir=tmp_path, enabled_providers=["ons"], transport=transport)


def test_readme_search_and_fetch(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Run the quick start against an offline ONS response, even without a rolling label."""
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    commands = [shlex.split(line)[1:] for line in readme.splitlines() if line.startswith("cbdata ")]
    search = next(args for args in commands if args[0] == "search")
    fetch = next(args for args in commands if args[0] == "fetch")
    assert main(["--cache-dir", str(tmp_path), *search]) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert fetch[1] in first.split()

    svc = _service(tmp_path, {LABOUR: _document("MGSX", "LMS")})
    try:
        assert main(fetch, service=svc) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["series_id"] == fetch[1]
        assert result["latest_value"] == 4.6
        assert result["source_url"] == f"https://www.ons.gov.uk{LABOUR}"
    finally:
        svc.close()


def test_curated_series_needs_one_request_and_explains_rolling_months(tmp_path: Path) -> None:
    months = [
        {"date": "2026 AUG", "value": "4.6", "label": "2026 JUL-SEP"},
        {"date": "2026 SEP", "value": "4.7", "label": "2026 AUG-OCT"},
    ]
    seen: list[httpx.Request] = []
    svc = _service(tmp_path, {LABOUR: _document("MGSX", "LMS", months=months)}, seen)
    series = svc.get_series("ons:LMS:MGSX.M")
    assert len(seen) == 1
    assert [(o.period, o.value) for o in series.observations] == [
        ("2026-08", 4.6),
        ("2026-09", 4.7),
    ]
    assert series.title.startswith("UK unemployment rate") and series.unit == "PC_ACT"
    assert "2026-09 covers 2026 AUG-OCT" in series.attributes["period_note"]
    assert series.source_url == f"https://www.ons.gov.uk{LABOUR}"
    assert series.last_updated == "2026-12-15T00:00:00.000Z"


@pytest.mark.parametrize(
    ("freq", "expected"),
    [
        ("M", [("2026-08", 4.6), ("2026-09", None)]),
        ("Q", [("2026-Q3", 4.5)]),
        ("A", [("2025", 4.9)]),
    ],
)
def test_any_code_is_found_and_each_frequency_is_its_own_series(
    tmp_path: Path, freq: str, expected: list[tuple[str, float | None]]
) -> None:
    abandoned = PRICES.replace("mm23", "mm22")
    found = {"items": [{"uri": abandoned}, {"uri": "/evil/../x"}, {"uri": PRICES}]}
    svc = _service(tmp_path, {"search": found, PRICES: _document("L7FP", "MM23")})
    series = svc.get_series(f"ons:MM23:L7FP.{freq}")
    assert [(o.period, o.value) for o in series.observations] == expected
    assert (series.frequency, series.unit, series.unit_multiplier) == (freq, "PC", 0)
    assert "period_note" not in series.attributes


@pytest.mark.parametrize(
    ("prefix", "unit", "expected"),
    [
        ("£", "m", ("GBP", 6)),
        ("", "000's", ("COUNT", 3)),
        ("", "Index, base year = 100", ("INDEX", 0)),
        ("£", "per week", ("£per week", 0)),
        ("", "", (None, 0)),
    ],
)
def test_units_keep_their_scale(
    tmp_path: Path, prefix: str, unit: str, expected: tuple[str | None, int]
) -> None:
    document = _document("L7FP", "MM23")
    document["description"].update(preUnit=prefix, unit=unit)
    svc = _service(tmp_path, {"search": {"items": [{"uri": PRICES}]}, PRICES: document})
    series = svc.get_series("ons:MM23:L7FP.M")
    assert (series.unit, series.unit_multiplier) == expected


def test_case_does_not_change_the_answer(tmp_path: Path) -> None:
    """Regression: 'ons:lms:mgsx.m' missed the publishing cycle and was called overdue."""
    seen: list[httpx.Request] = []
    svc = _service(tmp_path, {LABOUR: _document("MGSX", "LMS")}, seen)
    upper, lower = svc.get_series("ons:LMS:MGSX.M"), svc.get_series("ons:lms:mgsx.m")
    assert len(seen) == 1 and lower.series_id == upper.series_id
    assert lower.freshness == upper.freshness


def test_the_newest_month_keeps_its_own_label(tmp_path: Path) -> None:
    months = [
        {"date": "2026 SEP", "value": "4.7", "label": "2026 AUG-OCT"},
        {"date": "2026 AUG", "value": "4.6", "label": "2026 JUL-SEP"},
        None,
    ]
    svc = _service(tmp_path, {LABOUR: _document("MGSX", "LMS", months=months)})
    series = svc.get_series("ons:LMS:MGSX.M")
    assert [o.period for o in series.observations] == ["2026-08", "2026-09"]
    assert "2026-09 covers 2026 AUG-OCT" in series.attributes["period_note"]


@pytest.mark.parametrize(
    ("series_id", "answers", "code", "says"),
    [
        ("ons:MM23:D7G7", {}, ErrorCode.INVALID_ARGUMENT, "ons:MM23:D7G7.M"),
        ("ons:MM23:L7FP.M", {"search": {"items": []}}, ErrorCode.NOT_FOUND, "no time series"),
        ("ons:LMS:MGSX.M", {}, ErrorCode.NOT_FOUND, "not found"),
        ("ons:LMS:MGSX.M", {LABOUR: "<html>"}, ErrorCode.PROVIDER_UNAVAILABLE, "unreadable"),
        ("ons:LMS:MGSX.M", {LABOUR: "[]"}, ErrorCode.PROVIDER_UNAVAILABLE, "unexpected"),
        (
            "ons:LMS:MGSX.M",
            {LABOUR: _document("MGSX", "UNEM")},
            ErrorCode.PROVIDER_UNAVAILABLE,
            "another series",
        ),
        *(
            (
                "ons:LMS:MGSX.M",
                {LABOUR: _document("MGSX", "LMS", months=[{"date": odd, "value": "4.7"}])},
                ErrorCode.PROVIDER_UNAVAILABLE,
                "unexpected period",
            )
            for odd in ("2026 Q3", "2026", "", None)
        ),
        (
            "ons:LMS:MGSX.M",
            {LABOUR: _document("MGSX", "LMS", description="x")},
            ErrorCode.PROVIDER_UNAVAILABLE,
            "another series",
        ),
        (
            "ons:LMS:MGSX.M",
            {LABOUR: _document("MGSX", "LMS", months=[])},
            ErrorCode.NOT_FOUND,
            "'MGSX.Q', 'MGSX.A'",
        ),
    ],
)
def test_refusals_say_what_is_wrong(
    tmp_path: Path, series_id: str, answers: dict[str, Any], code: ErrorCode, says: str
) -> None:
    with pytest.raises(CentralBankError) as err:
        _service(tmp_path, answers).get_series(series_id)
    assert err.value.code == code and says in err.value.message


def test_a_dataset_can_be_searched_for_codes(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    items = [{"cdid": "L7FP", "title": "CPI INDEX 07.2.2.2 Petrol"}]
    svc = _service(tmp_path, {"search": {"count": 222, "items": items}}, seen)
    _, dimensions, remaining = svc.describe_dataset("ons:MM23", code_filter="petrol", limit=1)
    assert dimensions[0].codes == (("L7FP", "CPI INDEX 07.2.2.2 Petrol"),)
    assert (dimensions[0].total_codes, remaining) == (222, 221)
    params = seen[-1].url.params
    assert (params["dataset_ids"], params["q"]) == ("MM23", "petrol")
