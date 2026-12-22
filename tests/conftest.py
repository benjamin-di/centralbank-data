"""Pytest configuration: xdist-safe skip-reason ledger, Hypothesis profiles, and ECB fixtures."""

from __future__ import annotations

import datetime
import os
from typing import Any

import pytest
from hypothesis import settings

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.transport import HttpResponse, Transport

# Deterministic Hypothesis profiles (ci default, explore for local fuzzing)
settings.register_profile("ci", derandomize=True, deadline=None, database=None, max_examples=50)
settings.register_profile("explore", derandomize=False, deadline=None, max_examples=2000)
_profile = os.environ.get("HYPOTHESIS_PROFILE", "ci")
if os.environ.get("FLEET_JENKINS", "").lower() == "true":
    _profile = "ci"
settings.load_profile(_profile)

ALLOWED_SKIP_REASONS: frozenset[str] = frozenset()


class _SkipLedgerPlugin:
    def __init__(self, config: pytest.Config) -> None:
        self.config = config
        self.unexpected_skips: list[tuple[str, str]] = []

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if hasattr(self.config, "workerinput"):
            return
        if report.skipped and not getattr(report, "wasxfail", False):
            reason = ""
            if isinstance(report.longrepr, tuple) and len(report.longrepr) >= 3:
                reason = str(report.longrepr[2]).removeprefix("Skipped: ").strip()
            if reason not in ALLOWED_SKIP_REASONS:
                self.unexpected_skips.append((report.nodeid, reason))

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if hasattr(self.config, "workerinput"):
            return
        enforced = (
            os.environ.get("ENFORCE_SKIP_LEDGER") == "1"
            or os.environ.get("FLEET_JENKINS", "").lower() == "true"
        )
        if enforced and self.unexpected_skips:
            lines = [f"  - {nid}: {reason!r}" for nid, reason in self.unexpected_skips]
            raise pytest.UsageError(
                "Unallowlisted test skips detected under ENFORCE_SKIP_LEDGER=1:\n"
                + "\n".join(lines)
            )


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(_SkipLedgerPlugin(config), "skip_ledger")


def fixture_clock() -> datetime.datetime:
    """The moment the recorded fixtures were current, so they never age into 'overdue'."""
    return datetime.datetime(2026, 11, 30, 12, 0, tzinfo=datetime.UTC)


# --- Recorded-shape ECB XML & CSV Fixtures ---

ECB_DATAFLOW_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<mes:Structure xmlns:mes="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
               xmlns:str="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"
               xmlns:com="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">
  <mes:Structures>
    <str:Dataflows>
      <str:Dataflow id="EXR" agencyID="ECB" version="1.0">
        <com:Name xml:lang="en">Exchange Rates</com:Name>
        <str:Structure><Ref id="ECB_EXR1" agencyID="ECB" class="DataStructure"/></str:Structure>
      </str:Dataflow>
      <str:Dataflow id="FM" agencyID="ECB" version="1.0">
        <com:Name xml:lang="en">Financial market data</com:Name>
        <str:Structure><Ref id="ECB_FM1" agencyID="ECB" class="DataStructure"/></str:Structure>
      </str:Dataflow>
      <str:Dataflow id="HICP" agencyID="ECB" version="1.0">
        <com:Name xml:lang="en">Harmonised Index of Consumer Prices</com:Name>
        <str:Structure><Ref id="ECB_HICP1" agencyID="ECB" class="DataStructure"/></str:Structure>
      </str:Dataflow>
    </str:Dataflows>
  </mes:Structures>
</mes:Structure>
"""

ECB_EXR_DSD_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<mes:Structure xmlns:mes="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
               xmlns:str="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"
               xmlns:com="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">
  <mes:Structures>
    <str:Codelists>
      <str:Codelist id="CL_FREQ" agencyID="ECB">
        <str:Code id="D"><com:Name xml:lang="en">Daily</com:Name></str:Code>
        <str:Code id="M"><com:Name xml:lang="en">Monthly</com:Name></str:Code>
      </str:Codelist>
      <str:Codelist id="CL_CURRENCY" agencyID="ECB">
        <str:Code id="USD"><com:Name xml:lang="en">US dollar</com:Name></str:Code>
        <str:Code id="GBP"><com:Name xml:lang="en">UK pound sterling</com:Name></str:Code>
        <str:Code id="CHF"><com:Name xml:lang="en">Swiss franc</com:Name></str:Code>
      </str:Codelist>
    </str:Codelists>
    <str:DataStructures>
      <str:DataStructure id="ECB_EXR1" agencyID="ECB">
        <str:DataStructureComponents>
          <str:DimensionList>
            <str:Dimension id="FREQ" position="1">
              <str:LocalRepresentation><str:Enumeration><Ref id="CL_FREQ" class="Codelist"/></str:Enumeration></str:LocalRepresentation>
            </str:Dimension>
            <str:Dimension id="CURRENCY" position="2">
              <str:LocalRepresentation><str:Enumeration><Ref id="CL_CURRENCY" class="Codelist"/></str:Enumeration></str:LocalRepresentation>
            </str:Dimension>
          </str:DimensionList>
        </str:DataStructureComponents>
      </str:DataStructure>
    </str:DataStructures>
  </mes:Structures>
</mes:Structure>
"""

ECB_EXR_CSV = (
    "KEY,FREQ,CURRENCY,CURRENCY_DENOM,EXR_TYPE,EXR_SUFFIX,TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT,UNIT_MULT,TITLE\n"
    "EXR.D.USD.EUR.SP00.A,D,USD,EUR,SP00,A,2026-11-25,1.0935,A,USD,0,US dollar/Euro\n"
    "EXR.D.USD.EUR.SP00.A,D,USD,EUR,SP00,A,2026-11-26,1.0975,A,USD,0,US dollar/Euro\n"
    "EXR.D.USD.EUR.SP00.A,D,USD,EUR,SP00,A,2026-11-27,1.0957,H,USD,0,US dollar/Euro\n"
)

ECB_BSI_CSV = (
    "KEY,FREQ,TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT,UNIT_MULT,TITLE\n"
    "BSI.M.U2.Y.V.M30.X.1.U2.2300.Z01.E,M,2026-09,17650120,A,EUR,6,M3 stock\n"
    "BSI.M.U2.Y.V.M30.X.1.U2.2300.Z01.E,M,2026-10,17764067,P,EUR,6,M3 stock\n"
)

ECB_MNA_CSV = (
    "KEY,FREQ,UNIT_MEASURE,TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT_MULT,TITLE\n"
    "MNA.Q.Y.I9.W2.S1.S1.B.B1GQ._Z._Z._Z.EUR.LR.N,Q,EUR,2026-Q2,3200100.5,A,6,Euro area GDP\n"
)

ECB_HICP_CSV = (
    "KEY,FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT,UNIT_MULT,TITLE\n"
    "HICP.M.U2.N.000000.4D0.ANR,M,U2,2026-09,3.8,A,PCCH,0,HICP Inflation rate - Total\n"
    "HICP.M.U2.N.000000.4D0.ANR,M,U2,2026-10,4.0,P,PCCH,0,HICP Inflation rate - Total\n"
)

ECB_FM_DFR_CSV = (
    "KEY,FREQ,TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT,UNIT_MULT,TITLE\n"
    "FM.D.U2.EUR.4F.KR.DFR.LEV,D,2026-11-29,2.5,A,PCPA,0,ECB Deposit facility - date of changes (raw data)\n"
    "FM.D.U2.EUR.4F.KR.DFR.LEV,D,2026-11-30,2.5,A,PCPA,0,ECB Deposit facility - date of changes (raw data)\n"
)

ECB_EXR_MULTI_CSV = (
    "KEY,FREQ,CURRENCY,TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT,UNIT_MULT,TITLE\n"
    "EXR.D.USD.EUR.SP00.A,D,USD,2026-11-27,1.0957,A,USD,0,US dollar/Euro\n"
    "EXR.D.GBP.EUR.SP00.A,D,GBP,2026-11-27,0.83504,A,GBP,0,UK pound sterling/Euro\n"
)


class FakeTransport(Transport):
    """In-memory fake Transport for deterministic offline tests."""

    def __init__(self, routes: dict[str, HttpResponse | Exception] | None = None) -> None:
        self._routes: dict[str, HttpResponse | Exception] = dict(routes or {})
        self.calls: list[tuple[str, dict[str, str], dict[str, str]]] = []
        self._breakers: dict[str, Any] = {}

    def close(self) -> None:
        return None

    def breaker_status(self, provider: str) -> tuple[bool, int | None]:
        return False, None

    def get(
        self,
        url: str,
        *,
        provider: str,
        allowed_hosts: frozenset[str],
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        max_bytes: int | None = None,
        allow_redirects: bool = True,
    ) -> HttpResponse:
        self.calls.append((url, dict(headers or {}), dict(params or {})))
        for pattern, outcome in self._routes.items():
            if pattern in url:
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        raise CentralBankError(ErrorCode.NOT_FOUND, f"No fake route matched {url}")


def make_ecb_fake_transport() -> FakeTransport:
    return FakeTransport(
        {
            "/dataflow/all": HttpResponse(
                200, "https://data-api.ecb.europa.eu/service/dataflow/all", {}, ECB_DATAFLOW_XML
            ),
            "/datastructure/ECB/ECB_EXR1": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/datastructure/ECB/ECB_EXR1",
                {},
                ECB_EXR_DSD_XML,
            ),
            "/data/EXR/D.USD.EUR.SP00.A": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A",
                {"last-modified": "Fri, 27 Nov 2026 15:00:00 GMT"},
                ECB_EXR_CSV.encode(),
            ),
            "/data/BSI/M.U2.Y.V.M30.X.1.U2.2300.Z01.E": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/data/BSI/M.U2.Y.V.M30.X.1.U2.2300.Z01.E",
                {"last-modified": "Fri, 27 Nov 2026 09:00:00 GMT"},
                ECB_BSI_CSV.encode(),
            ),
            "/data/MNA/Q.Y.I9.W2.S1.S1.B.B1GQ._Z._Z._Z.EUR.LR.N": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/data/MNA/Q.Y.I9.W2.S1.S1.B.B1GQ._Z._Z._Z.EUR.LR.N",
                {},
                ECB_MNA_CSV.encode(),
            ),
            "/data/HICP/M.U2.N.000000.4D0.ANR": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/data/HICP/M.U2.N.000000.4D0.ANR",
                {},
                ECB_HICP_CSV.encode(),
            ),
            "/data/FM/D.U2.EUR.4F.KR.DFR.LEV": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/data/FM/D.U2.EUR.4F.KR.DFR.LEV",
                {},
                ECB_FM_DFR_CSV.encode(),
            ),
            "/data/EXR/D..EUR.SP00.A": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/data/EXR/D..EUR.SP00.A",
                {},
                ECB_EXR_MULTI_CSV.encode(),
            ),
            "/data/EXR/BAD.DIM": HttpResponse(
                400,
                "https://data-api.ecb.europa.eu/service/data/EXR/BAD.DIM",
                {"content-type": "text/html"},
                b"<html><body>Bad Request</body></html>",
            ),
            "/data/EXR/D.ZZZ.EUR.SP00.A": HttpResponse(
                404,
                "https://data-api.ecb.europa.eu/service/data/EXR/D.ZZZ.EUR.SP00.A",
                {"content-type": "application/problem+json"},
                b'{"title":"Not Found","status":404}',
            ),
            "/data/EXR/D.EMPTY.EUR.SP00.A": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/data/EXR/D.EMPTY.EUR.SP00.A",
                {"content-type": "text/csv"},
                b"",
            ),
        }
    )
