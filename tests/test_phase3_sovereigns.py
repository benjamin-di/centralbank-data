"""Phase 3 offline contract tests: SNB, Sveriges Riksbank, and Danmarks Nationalbank."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from centralbank_data.service import CentralBankService
from centralbank_data.transport import HttpResponse
from tests.conftest import FakeTransport

SNB_LZ_CSV = (
    '\ufeff"CubeId";"snbgwdzid"\n'
    '"PublishingDate";"2026-11-23 10:00"\n'
    "\n"
    '"Date";"D0";"Value"\n'
    '"2026-11-20";"LZ";"0"\n'
)

SNB_DKK100_CSV = (
    '\ufeff"CubeId";"devkum"\n'
    '"PublishingDate";"2026-11-02 14:30"\n'
    "\n"
    '"Date";"D0";"D1";"Value"\n'
    '"2026-10";"M0";"DKK100";"12.42075"\n'
)

SNB_10Y_CSV = (
    '\ufeff"CubeId";"rendoblid"\n'
    '"PublishingDate";"2026-11-27 12:00"\n'
    "\n"
    '"Date";"D0";"Value"\n'
    '"2026-11-26";"10J0";"0.425"\n'
)

RIKSBANK_POLICY_JSON = json.dumps(
    [{"date": "2026-11-25", "value": 1.75}, {"date": "2026-11-26", "value": 1.75}]
).encode("utf-8")

RIKSBANK_SWESTR_JSON = json.dumps([{"date": "2026-11-20", "rate": 1.878, "volume": 65508}]).encode(
    "utf-8"
)

DK_TABLES_JSON = json.dumps(
    [
        {"id": "FOLK1A", "text": "Population"},
        {"id": "DNRENTD", "text": "Interest rates"},
        {"id": "DNVALD", "text": "Exchange rates"},
    ]
).encode("utf-8")

DK_DNRENTD_CSV = (
    "\ufeffINSTRUMENT;LAND;OPGOER;TID;INDHOLD\n"
    "ODKNAA;DK;E;2026M11D25;2.1000\n"
    "ODKNAA;DK;E;2026M11D26;2.1000\n"
)


class _Phase3Transport(FakeTransport):
    def __init__(self) -> None:
        super().__init__()
        self.post_calls: list[tuple[str, dict[str, Any]]] = []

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
        p = params or {}
        if provider == "snb":
            if "snbgwdzid" in url:
                return HttpResponse(200, url, {}, SNB_LZ_CSV.encode())
            if "devkum" in url and "DKK100" in p.get("dimSel", ""):
                return HttpResponse(200, url, {}, SNB_DKK100_CSV.encode())
            if "rendoblid" in url:
                return HttpResponse(200, url, {}, SNB_10Y_CSV.encode())
        if provider == "riksbank":
            if "/swea/v1/Observations/SECBREPOEFF" in url:
                return HttpResponse(200, url, {}, RIKSBANK_POLICY_JSON)
            if "/swestr/v1/all/SWESTR" in url:
                return HttpResponse(200, url, {}, RIKSBANK_SWESTR_JSON)
        if provider == "nationalbanken" and url.endswith("/tables"):
            return HttpResponse(200, url, {}, DK_TABLES_JSON)
        return super().get(
            url,
            provider=provider,
            allowed_hosts=allowed_hosts,
            headers=headers,
            params=params,
            max_bytes=max_bytes,
        )

    def post(
        self,
        url: str,
        *,
        provider: str,
        allowed_hosts: frozenset[str],
        json_body: dict[str, object],
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> HttpResponse:
        self.post_calls.append((url, dict(json_body)))
        if provider == "nationalbanken" and url.endswith("/data"):
            return HttpResponse(200, url, {}, DK_DNRENTD_CSV.encode())
        return HttpResponse(404, url, {}, b"")


def test_snb_dimsel_bom_preamble_10y_and_per_100_scaling(tmp_path: Path) -> None:
    transport = _Phase3Transport()
    svc = CentralBankService(cache_dir=tmp_path, transport=transport)

    lz = svc.get_series("snb:snbgwdzid:D0=LZ")
    assert lz.observations[0].value == 0.0
    assert lz.last_updated == "2026-11-23 10:00"
    assert any(p.get("dimSel") == "D0(LZ)" for _, _, p in transport.calls)

    y10 = svc.get_series("snb:rendoblid:D0=10J0")
    assert y10.observations[0].value == 0.425

    # Per-100 currency DKK100 is normalized by dividing by 100 and annotated in attributes
    dkk = svc.get_series("snb:devkum:D0=M0,D1=DKK100")
    assert dkk.observations[0].value == pytest.approx(0.1242075)
    assert dkk.attributes["raw_scale"] == "per_100"
    assert dkk.attributes["normalized_scale"] == "per_1"


def test_riksbank_swea_swestr_and_optional_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RIKSBANK_API_KEY", "test-key-value")
    transport = _Phase3Transport()
    svc = CentralBankService(cache_dir=tmp_path, transport=transport)

    pol = svc.get_series("riksbank:SWEA:SECBREPOEFF")
    assert pol.observations[-1].value == 1.75

    swestr = svc.get_series("riksbank:SWESTR:SWESTR")
    assert swestr.observations[0].value == 1.878

    rb_hdrs = [h for u, h, _ in transport.calls if "riksbank.se" in u]
    assert rb_hdrs and all(h.get("Ocp-Apim-Subscription-Key") == "test-key-value" for h in rb_hdrs)


def test_nationalbanken_dn_filter_post_data_and_date_parsing(tmp_path: Path) -> None:
    transport = _Phase3Transport()
    svc = CentralBankService(cache_dir=tmp_path, transport=transport)

    # sync_catalog filters strictly to DN* tables (excludes FOLK1A)
    count, _ = svc.sync_catalog("nationalbanken")
    assert count == 2

    rate = svc.get_series("nationalbanken:DNRENTD:INSTRUMENT=ODKNAA,LAND=DK,OPGOER=E")
    assert [(o.period, o.value) for o in rate.observations] == [
        ("2026-11-25", 2.1),
        ("2026-11-26", 2.1),
    ]
    assert len(transport.post_calls) == 1
    _, body = transport.post_calls[0]
    assert body["table"] == "DNRENTD"
    codes = {v["code"] for v in body["variables"]}
    assert codes == {"INSTRUMENT", "LAND", "OPGOER", "Tid"}
