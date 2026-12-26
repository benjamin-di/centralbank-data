"""Same-publisher fallbacks for maintenance windows."""

from __future__ import annotations

import datetime
import io
import zipfile
from pathlib import Path

import httpx
import pytest

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import SeriesData
from centralbank_data.service import CentralBankService
from centralbank_data.transport import Transport

TODAY = datetime.datetime.now(datetime.UTC).date()
DK = "nationalbanken:DNRENTD:INSTRUMENT=OIBNAA,LAND=DK,OPGOER=E"


def _archive(rows: str, name: str = "WS_CBPOL_csv_col.csv") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            name,
            f"FREQ,Frequency,REF_AREA,Reference area,Series,2001-01,2001-01-02,{TODAY}\n" + rows,
        )
    return buf.getvalue()


def test_bis_bulk_matches_exact_keys_on_outage_and_open_breaker(tmp_path: Path) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "stats.bis.org":
            return httpx.Response(503)
        assert str(request.url) == "https://data.bis.org/static/bulk/WS_CBPOL_csv_col.zip"
        return httpx.Response(
            200,
            content=_archive(
                "M,Monthly,JP,Japan,M:JP,9,,\nD,Daily,JP,Japan,D:JP,,NaN,1.25\nD,Daily,US,USA,D:US,,3,4.125\n"
            ),
        )

    transport = Transport(
        breaker_threshold=1,
        sleeper=lambda _: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["bis"], transport=transport)
    ids = ["bis:WS_CBPOL:D.JP", "bis:WS_CBPOL:D.US"]
    out = svc.get_many(ids)
    jp, us = out.values()
    assert isinstance(jp, SeriesData) and isinstance(us, SeriesData)
    assert jp.latest_value == 1.25 and us.latest_value == 4.125
    assert jp.unit == "Per cent per year" and jp.frequency == "D"
    assert jp.attributes["fallback"] and jp.source_url.endswith("WS_CBPOL_csv_col.zip")
    assert [o.value for o in us.observations] == [3, 4.125]
    assert svc.get_series(ids[0], refresh=True).latest_value == 1.25
    assert calls.count("stats.bis.org") == 2


@pytest.mark.parametrize(
    "body",
    [
        b"not zip",
        _archive("D,Daily,US,USA,D:JP,,1,2\n"),
        _archive("D,Daily,JP,Japan,D:JP,,1,inf\n"),
        _archive("D,Daily,JP,Japan,D:JP,,1,\n"),
        _archive("D,Daily,JP,Japan,D:JP,,1,2\n", "other.csv"),
    ],
)
def test_bis_rejects_corrupt_mismatched_or_old_archives(tmp_path: Path, body: bytes) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "stats.bis.org":
            return httpx.Response(500)
        return httpx.Response(200, content=body)

    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["bis"],
        transport=Transport(client=httpx.Client(transport=httpx.MockTransport(handler))),
    )
    with pytest.raises(CentralBankError) as error:
        svc.get_series("bis:WS_CBPOL:D.JP")
    assert error.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert svc._cache.get_series("bis:WS_CBPOL:D.JP") is None


@pytest.mark.parametrize(
    ("status", "code"), [(429, ErrorCode.RATE_LIMITED), (404, ErrorCode.NOT_FOUND)]
)
def test_no_alternate_requests_on_limits_or_missing_keys(
    tmp_path: Path, status: int, code: ErrorCode
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host in {"stats.bis.org", "api.statbank.dk"}
        return httpx.Response(status)

    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["bis", "nationalbanken"],
        transport=Transport(client=httpx.Client(transport=httpx.MockTransport(handler))),
    )
    for sid in ("bis:WS_CBPOL:D.US", DK) * 2:
        with pytest.raises(CentralBankError) as error:
            svc.get_series(sid)
        assert error.value.code == code


def test_danish_changes_never_replace_daily_history(tmp_path: Path) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if len(calls) == 1:
            return httpx.Response(200, text="TID;INDHOLD\n2020M01D02;1.0\n")
        if request.url.host == "api.statbank.dk":
            assert request.extensions["timeout"]["connect"] <= 5
            assert request.extensions["timeout"]["read"] == 60
            raise httpx.ConnectTimeout("down")
        assert request.url.host == "webapi.nationalbanken.dk"
        return httpx.Response(
            200,
            json={
                "rates": [
                    {"date": f"{TODAY}T00:00:00", "rateCode": {"code": "DIS"}, "rate": 3.0},
                    {"date": f"{TODAY}T00:00:00", "rateCode": {"code": "IND"}, "rate": 2.35},
                ]
            },
        )

    transport = Transport(patience=2, client=httpx.Client(transport=httpx.MockTransport(handler)))
    svc = CentralBankService(
        cache_dir=tmp_path, enabled_providers=["nationalbanken"], transport=transport
    )
    assert svc.get_series(DK).latest_value == 1
    result = svc.get_series(DK, refresh=True)
    assert "change dates" in result.attributes["history"] and result.latest_value == 2.35
    assert calls == ["api.statbank.dk", "api.statbank.dk", "webapi.nationalbanken.dk"]
    assert svc.get_series(DK).latest_value == 1
    assert svc.get_series(DK.replace("OIBNAA", "ODKNAA")).latest_value == 3


def test_one_outdated_member_does_not_hide_a_current_rate(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "stats.bis.org":
            return httpx.Response(500)
        return httpx.Response(
            200, content=_archive("D,Daily,JP,Japan,D:JP,,1,\nD,Daily,US,USA,D:US,,3,4.125\n")
        )

    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["bis"],
        transport=Transport(client=httpx.Client(transport=httpx.MockTransport(handler))),
    )
    result = svc.compare_indicators("policy_rate", countries=["JP", "US"])
    assert result.status == "partial"
    by_country = {e.country: e for e in result.entries}
    assert by_country["US"].fallback == "BIS bulk CSV"
    assert by_country["US"].latest_value == 4.125
    assert not by_country["JP"].ok


def test_bis_archive_size_checked_before_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("centralbank_data.providers.bis.MAX_RESPONSE_BYTES", 80)
    body = _archive("D,Daily,JP,Japan,D:JP,,1,2\n")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "stats.bis.org":
            return httpx.Response(500)
        return httpx.Response(200, content=body)

    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["bis"],
        transport=Transport(client=httpx.Client(transport=httpx.MockTransport(handler))),
    )
    with pytest.raises(CentralBankError) as err:
        svc.get_series("bis:WS_CBPOL:D.JP")
    assert err.value.code == ErrorCode.PROVIDER_UNAVAILABLE


@pytest.mark.parametrize("date", ["2001-01-02", "2999-01-02", "invalid"])
def test_danish_rate_changes_need_a_recent_observation(tmp_path: Path, date: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.statbank.dk":
            raise httpx.ConnectTimeout("down")
        return httpx.Response(
            200, json={"rates": [{"date": date, "rateCode": {"code": "IND"}, "rate": 2.5}]}
        )

    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["nationalbanken"],
        transport=Transport(client=httpx.Client(transport=httpx.MockTransport(handler))),
    )
    with pytest.raises(CentralBankError) as err:
        svc.get_series(DK)
    assert err.value.code == ErrorCode.PROVIDER_UNAVAILABLE


def test_newer_daily_cache_wins_over_an_older_alternate_publication(tmp_path: Path) -> None:
    now = [datetime.datetime.now(datetime.UTC)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.statbank.dk":
            if now[0].date() == TODAY:
                return httpx.Response(200, text=f"TID;INDHOLD\n{TODAY:%YM%mD%d};2.5\n")
            raise httpx.ConnectTimeout("down")
        previous = TODAY - datetime.timedelta(days=1)
        return httpx.Response(
            200,
            json={"rates": [{"date": str(previous), "rateCode": {"code": "IND"}, "rate": 2.25}]},
        )

    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["nationalbanken"],
        transport=Transport(client=httpx.Client(transport=httpx.MockTransport(handler))),
        clock=lambda: now[0],
    )
    assert svc.get_series(DK).latest_value == 2.5
    now[0] += datetime.timedelta(days=1)
    (row,) = svc.compare_indicators("policy_rate", countries=["DK"]).entries
    assert row.stale and row.latest_value == 2.5 and row.fallback is None
    with pytest.raises(CentralBankError) as err:
        svc.get_series(DK, refresh=True)
    assert err.value.code == ErrorCode.PROVIDER_UNAVAILABLE
