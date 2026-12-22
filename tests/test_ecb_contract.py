"""Contract tests for CentralBankService and ECB SDMX 2.1 provider using recorded-shape fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.service import CentralBankService
from tests.conftest import fixture_clock, make_ecb_fake_transport


@pytest.mark.surface("sdk:CentralBankService.list_providers")
def test_sdk_list_providers(tmp_path: Path) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    provs = svc.list_providers()
    assert {p.provider for p in provs} == {
        "bbk",
        "bde",
        "bdp",
        "bea",
        "bis",
        "boe",
        "ecb",
        "estat",
        "fed",
        "imf",
        "nationalbanken",
        "nb",
        "nbb",
        "oecd",
        "ons",
        "riksbank",
        "snb",
    }
    ecb = next(p for p in provs if p.provider == "ecb")
    assert ecb.seed_series >= 98


@pytest.mark.surface("sdk:CentralBankService.sync_catalog")
def test_sdk_sync_catalog_preserves_dsd_structure_refs(tmp_path: Path) -> None:
    transport = make_ecb_fake_transport()
    svc = CentralBankService(cache_dir=tmp_path, transport=transport)
    count, synced_at = svc.sync_catalog("ecb")
    assert count == 3
    assert synced_at
    # Verify /dataflow/all is called WITHOUT detail=allstubs
    url, _, params = transport.calls[0]
    assert url.endswith("/dataflow/all")
    assert "detail" not in params


@pytest.mark.surface("sdk:CentralBankService.search")
def test_sdk_search_curated_and_synced_datasets(tmp_path: Path) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    svc.sync_catalog("ecb")

    hits = svc.search("EUR/USD")
    assert hits and hits[0].kind == "series"
    assert hits[0].id == "ecb:EXR:D.USD.EUR.SP00.A"

    ds_hits = svc.search("Exchange Rates")
    assert any(h.kind == "dataset" and h.id == "ecb:EXR" for h in ds_hits)


@pytest.mark.surface("sdk:CentralBankService.describe_dataset")
def test_sdk_describe_dataset_with_filter_and_pagination(tmp_path: Path) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    ds, dims, remaining = svc.describe_dataset("ecb:EXR", limit=2, offset=0)
    assert ds.dataset_id == "EXR"
    assert ds.structure_id == "ECB_EXR1"
    assert [d.dimension_id for d in dims] == ["FREQ", "CURRENCY"]
    assert remaining == 1

    _, dims_f, rem_f = svc.describe_dataset("ecb:EXR", code_filter="pound")
    curr_dim = next(d for d in dims_f if d.dimension_id == "CURRENCY")
    assert curr_dim.codes == (("GBP", "UK pound sterling"),)
    assert rem_f == 0


@pytest.mark.surface("sdk:CentralBankService.get_series")
def test_sdk_get_series_ecb_dialects_and_errors(tmp_path: Path) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())

    # EXR full CSV
    exr = svc.get_series("ecb:EXR:D.USD.EUR.SP00.A")
    assert exr.unit == "USD"
    assert exr.unit_multiplier == 0
    assert len(exr.observations) == 3
    assert exr.observations[-1].status == "H"

    # FM/D uses curated seed title (not ECB's misleading raw "date of changes (raw data)")
    dfr = svc.get_series("ecb:FM:D.U2.EUR.4F.KR.DFR.LEV")
    assert "Deposit Facility Rate" in dfr.title
    assert "date of changes" not in dfr.title

    # BSI preserves UNIT_MULT=6 and OBS_STATUS=P
    bsi = svc.get_series("ecb:BSI:M.U2.Y.V.M30.X.1.U2.2300.Z01.E")
    assert bsi.unit == "EUR"
    assert bsi.unit_multiplier == 6
    assert bsi.observations[-1].status == "P"

    # MNA resolves unit from UNIT_MEASURE candidate column
    mna = svc.get_series("ecb:MNA:Q.Y.I9.W2.S1.S1.B.B1GQ._Z._Z._Z.EUR.LR.N")
    assert mna.unit == "EUR"
    assert mna.unit_multiplier == 6
    assert mna.observations[0].period == "2026-Q2"

    # HICP new 4D0 key
    hicp = svc.get_series("ecb:HICP:M.U2.N.000000.4D0.ANR")
    assert hicp.observations[-1].value == 4.0

    # ECB 400 HTML -> invalid_argument
    with pytest.raises(CentralBankError) as exc400:
        svc.get_series("ecb:EXR:BAD.DIM")
    assert exc400.value.code == ErrorCode.INVALID_ARGUMENT

    # ECB 404 problem+json -> not_found
    with pytest.raises(CentralBankError) as exc404:
        svc.get_series("ecb:EXR:D.ZZZ.EUR.SP00.A")
    assert exc404.value.code == ErrorCode.NOT_FOUND

    # ECB 200 empty body -> empty observations tuple
    empty = svc.get_series("ecb:EXR:D.EMPTY.EUR.SP00.A")
    assert empty.observations == ()


@pytest.mark.surface("sdk:CentralBankService.select")
def test_sdk_select_uncached_requires_bound(tmp_path: Path) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    with pytest.raises(CentralBankError) as exc_info:
        svc.select("ecb", "EXR", "D..EUR.SP00.A")
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT

    series_list = svc.select("ecb", "EXR", "D..EUR.SP00.A", last_n=1)
    assert {s.series_id for s in series_list} == {
        "ecb:EXR:D.USD.EUR.SP00.A",
        "ecb:EXR:D.GBP.EUR.SP00.A",
    }


@pytest.mark.surface("sdk:CentralBankService.status")
def test_sdk_status_and_canary(tmp_path: Path) -> None:
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb"],
        transport=make_ecb_fake_transport(),
        clock=fixture_clock,
    )
    st_offline = svc.status(check=False)
    assert st_offline[0].canary_ok is None
    st_live = svc.status(check=True)
    assert st_live[0].canary_ok is True
