"""IMF: projections, display scales, code lists, and large batches."""

from __future__ import annotations

import datetime
from pathlib import Path

import httpx
import pytest

from centralbank_data.countries import COUNTRIES, ISO3, UNCURATED_COUNTRIES
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import Observation
from centralbank_data.providers.registry import load_provider_configs
from centralbank_data.providers.sdmx_engine import _only_actual
from centralbank_data.service import _MAX_UNION, CentralBankService, _group_single_dim_unions
from centralbank_data.transport import Transport

YEAR = datetime.datetime.now(datetime.UTC).year


def _service(tmp_path: Path, handler: object) -> CentralBankService:
    transport = Transport(
        min_interval_seconds=0.0,
        sleeper=lambda _s: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),  # type: ignore[arg-type]
    )
    return CentralBankService(cache_dir=tmp_path, enabled_providers=["imf"], transport=transport)


def _answer(body: str, status: int = 200) -> object:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body.encode(), request=request)

    return handler


@pytest.mark.parametrize(
    ("named", "latest"),
    [
        (f"{YEAR - 1}", YEAR - 1),
        # A fiscal year may be filed under either year: only the first is certainly over
        (f"FY{YEAR - 1}/{(YEAR) % 100:02d}", YEAR - 1),
        ("", YEAR - 2),
    ],
)
def test_a_projection_is_never_the_latest_value(tmp_path: Path, named: str, latest: int) -> None:
    rows = [f"WEO,SGP,NGDP_RPCH,A,{y},{y - 2000}.5,9,{named}" for y in range(YEAR - 5, YEAR + 6)]
    body = "DATAFLOW,COUNTRY,INDICATOR,FREQUENCY,TIME_PERIOD,OBS_VALUE,SCALE,"
    body += "LATEST_ACTUAL_ANNUAL_DATA\n" + "\n".join(rows)
    asked: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, content=body.encode(), request=request)

    series = _service(tmp_path, handler).get_series("imf:WEO:SGP.NGDP_RPCH.A")
    assert (series.latest_period, series.observations[-1].period) == (str(latest), str(latest))
    assert f"after {latest} left out" in series.attributes["projections"]
    assert "detail" not in asked[0].url.params  # the last actual year is one of the details


def test_the_stated_scale_is_a_display_hint_and_future_months_are_mistakes(tmp_path: Path) -> None:
    body = (
        "DATAFLOW,COUNTRY,INDICATOR,UNIT,FREQUENCY,TIME_PERIOD,OBS_VALUE,SCALE\n"
        "IL,SGP,RXF11_REVS,USD,M,2026-M09,,6\n"
        "IL,SGP,RXF11_REVS,USD,M,2026-M10,431499945753.5,6\n"
        f"IL,SGP,RXF11_REVS,USD,M,{YEAR + 1}-M12,1.0,6\n"
    )
    series = _service(tmp_path, _answer(body)).get_series("imf:IL:SGP.RXF11_REVS.USD.M")
    assert (series.latest_period, series.latest_value) == ("2026-10", 431499945753.5)
    assert (
        series.unit_label == "US dollars" and "1 values after" in series.attributes["projections"]
    )


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (403, "", ErrorCode.INVALID_ARGUMENT),  # what it sends for a dataset or key that is wrong
        (200, "DATAFLOW,COUNTRY,TIME_PERIOD,OBS_VALUE\n", ErrorCode.NOT_FOUND),
    ],
)
def test_an_unknown_key_is_not_an_outage(
    tmp_path: Path, status: int, body: str, code: ErrorCode
) -> None:
    with pytest.raises(CentralBankError) as err:
        _service(tmp_path, _answer(body, status)).get_series("imf:BOP:SGP.NOPE.Q")
    assert err.value.code == code


def test_code_lists_below_the_concepts_are_found_and_old_editions_hidden(tmp_path: Path) -> None:
    ref = '<Ref maintainableParentID="CS_BOP" id="{}" class="Concept"/>'
    structure = f"""<Structure xmlns:xml="http://www.w3.org/XML/1998/namespace">
      <Codelist id="CL_IND"><Code id="CAB"><Name xml:lang="en">Current account</Name></Code>
        <Code id="G"><Name xml:lang="en">Goods</Name></Code></Codelist>
      <Codelist id="CL_OTHER"><Code id="X"><Name xml:lang="en">Current</Name></Code></Codelist>
      <ConceptScheme id="CS_BOP"><Concept id="INDICATOR"><Name xml:lang="en">Indicator</Name>
        <Ref id="CL_IND" class="Codelist"/></Concept></ConceptScheme>
      <ConceptScheme id="CS_OTHER"><Concept id="INDICATOR"><Name xml:lang="en">Indicator</Name>
        <Ref id="CL_OTHER" class="Codelist"/></Concept></ConceptScheme>
      <Dimension id="INDICATOR" position="0"><ConceptIdentity>{ref.format("INDICATOR")}
        </ConceptIdentity><ConceptRole><Ref maintainableParentID="CS_ROLES" id="ROLE"
        class="Concept"/></ConceptRole></Dimension></Structure>"""
    flow = '<Dataflow id="{0}" agencyID="IMF.STA"><Name xml:lang="en">{0}</Name>'
    flow += '<Ref id="DSD_BOP" agencyID="IMF.STA" class="DataStructure"/></Dataflow>'
    flows = f"<Structure>{flow.format('BOP')}{flow.format('BOP_2026_JAN_VINTAGE')}</Structure>"

    def handler(request: httpx.Request) -> httpx.Response:
        body = structure if "datastructure" in request.url.path else flows
        return httpx.Response(200, content=body.encode(), request=request)

    svc = _service(tmp_path, handler)
    assert svc.sync_catalog("imf")[0] == 1
    _, dims, _ = svc.describe_dataset("imf:BOP", code_filter="current")
    assert [(d.dimension_id, d.codes) for d in dims] == [
        ("INDICATOR", (("CAB", "Current account"),))
    ]


def test_every_country_has_a_code_and_batches_stay_small() -> None:
    assert set(ISO3) == set(COUNTRIES | UNCURATED_COUNTRIES) - {"EA"}
    assert len(set(ISO3.values())) == len(ISO3)
    seeds = load_provider_configs()["imf"].seed_series
    keys = [s.key for s in seeds if s.key.endswith(".NGDPD.A")]
    groups = _group_single_dim_unions(keys)
    assert len(keys) > 2 * _MAX_UNION and max(len(m) for _, m in groups) == _MAX_UNION
    assert sorted(k for _, members in groups for k in members) == sorted(keys)


@pytest.mark.parametrize("dataset", ["IMF.RES,WEO,9.0.0", "WEO_2026_APR_VINTAGE"])
def test_other_names_of_the_outlook_leave_projections_out_too(tmp_path: Path, dataset: str) -> None:
    asked: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        body = "DATAFLOW,COUNTRY,FREQUENCY,TIME_PERIOD,OBS_VALUE,LATEST_ACTUAL_ANNUAL_DATA\n"
        body += "WEO,SDN,A,2019,1.0,2019\nWEO,SDN,A,2024,2.0,2019\n"
        return httpx.Response(200, content=body.encode(), request=request)

    series = _service(tmp_path, handler).get_series(f"imf:{dataset}:SDN.A")
    assert series.latest_period == "2019" and "detail" not in asked[0].url.params


def test_the_last_values_asked_for_are_actual_ones(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params["lastNObservations"])
        rows = [f"ER,USA,A,{y},{y}.0" for y in range(2000, YEAR + 3)][-n:]
        body = "DATAFLOW,COUNTRY,FREQUENCY,TIME_PERIOD,OBS_VALUE\n"
        return httpx.Response(200, content=(body + "\n".join(rows)).encode(), request=request)

    found = _service(tmp_path, handler).select("imf", "ER", "USA.A", last_n=2)
    assert [o.period for o in found[0].observations] == [str(YEAR - 2), str(YEAR - 1)]


def test_the_last_actual_year_may_be_long_ago(tmp_path: Path) -> None:
    """Sudan's unemployment has been projected since 2011."""

    def handler(request: httpx.Request) -> httpx.Response:
        rows = [f"WEO,SDN,A,{y},{y}.0,2011" for y in range(2000, 2032)]
        rows = rows[-int(request.url.params.get("lastNObservations", "99")) :]
        body = "DATAFLOW,COUNTRY,FREQUENCY,TIME_PERIOD,OBS_VALUE,LATEST_ACTUAL_ANNUAL_DATA\n"
        return httpx.Response(200, content=(body + "\n".join(rows)).encode(), request=request)

    found = _service(tmp_path, handler).select("imf", "WEO", "SDN.A", last_n=2)
    assert [o.period for o in found[0].observations] == ["2010", "2011"]


def test_a_period_counts_only_when_it_is_over() -> None:
    """Outlooks other than the WEO name no last actual year at all."""

    def months(*pairs: tuple[str, datetime.date]) -> list[Observation]:
        return [Observation(p, d, 1.0) for p, d in pairs]

    april, may = datetime.date(2026, 4, 30), datetime.date(2026, 5, 31)
    kept, note = _only_actual(months(("2026-04", april), ("2026-05", may)), None, "2026-05-15T00")
    assert [o.period for o in kept] == ["2026-04"] and "1 values after 2026-05-14" in note
    # The last day of a period is still part of it
    assert not _only_actual(months(("2026-04", april)), None, "2026-04-30T00")[0]
    year = months(("2025", datetime.date(2025, 12, 31)), ("2026", datetime.date(2026, 12, 31)))
    assert [o.period for o in _only_actual(year, None, "2026-05-15T00")[0]] == ["2025"]


def test_bhutan_uses_annual_labour_statistics_and_keeps_exact_outlook(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "/LS/" in request.url.path:
            body = "DATAFLOW,COUNTRY,INDICATOR,TYPE_OF_TRANSFORMATION,FREQUENCY,TIME_PERIOD,OBS_VALUE\nLS,BTN,U,PT,A,2024,3.29\n"
        else:
            body = "DATAFLOW,COUNTRY,INDICATOR,FREQUENCY,TIME_PERIOD,OBS_VALUE,LATEST_ACTUAL_ANNUAL_DATA\nWEO,BTN,LUR,A,2023,3.5,2023\nWEO,BTN,LUR,A,2025,4.5,2023\n"
        return httpx.Response(200, text=body)

    svc = _service(tmp_path, handler)
    (row,) = svc.compare_indicators("unemployment_rate", countries=["BT"]).entries
    assert (row.series_id, row.latest_value, row.unit) == ("imf:LS:BTN.U.PT.A", 3.29, "PC_ACT")
    assert svc.get_series("imf:WEO:BTN.LUR.A").latest_period == "2023"
