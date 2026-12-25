"""Fact query builders for EBA Transparency, EBA Stress Test, and ECB SSM Stress Test."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from typing import Any

from centralbank_data.supervisory.manifest import load_supervisory_units
from centralbank_data.supervisory.models import (
    BankFactRow,
    BankFactsResult,
    BreakdownPreset,
    SortBy,
    SupervisoryDataset,
)

BankResolver = Callable[[sqlite3.Connection, Sequence[str]], tuple[list[int], bool]]


def _resolve_unit(item_code: str, template: str) -> str:
    """Resolve a unit from the installed map, not from the copy stored at ingest time."""
    return load_supervisory_units().resolve(item_code, template=template)


def _unit_of(row: sqlite3.Row) -> str | None:
    template = row["metric_template"]
    return None if template is None else _resolve_unit(str(row["item_code"]), str(template))


def load_dim_codes(
    conn: sqlite3.Connection, exercise_family: str
) -> tuple[dict[tuple[str, str], str], dict[str, tuple[str, str | None]], dict[str, int]]:
    rows = conn.execute(
        "SELECT dimension, code, label, iso_code FROM dim_codes WHERE exercise_family = ?",
        (exercise_family,),
    ).fetchall()
    labels: dict[tuple[str, str], str] = {}
    country_info: dict[str, tuple[str, str | None]] = {}
    iso_to_code: dict[str, int] = {}
    for r in rows:
        dim = str(r["dimension"])
        code = str(r["code"])
        lbl = str(r["label"])
        iso = str(r["iso_code"]).upper() if r["iso_code"] else None
        labels[(dim, code)] = lbl
        if dim == "country":
            country_info[code] = (lbl, iso)
            if iso and code.lstrip("-").isdigit():
                iso_to_code[iso] = int(code)
    return labels, country_info, iso_to_code


def resolve_counterparty_country_code(
    raw: str,
    iso_to_code: dict[str, int],
    country_info: dict[str, tuple[str, str | None]],
) -> int | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.lstrip("-").isdigit():
        return int(cleaned)
    upper = cleaned.upper()
    if upper in iso_to_code:
        return iso_to_code[upper]
    for code_str, (lbl, _iso) in country_info.items():
        if lbl.strip().upper() == upper and code_str.lstrip("-").isdigit():
            return int(code_str)
    return None


def _empty_result(dataset: SupervisoryDataset, exercise: str | None) -> BankFactsResult:
    return BankFactsResult(
        dataset=dataset,
        exercise=exercise,
        synced=True,
        returned=0,
        truncated=False,
        rows=(),
    )


def _build_fact_filters(
    conn: sqlite3.Connection,
    resolve_bank_ids: BankResolver,
    *,
    banks: Sequence[str] | None,
    country: str | None,
    exercise: str | None,
    metrics: Sequence[str] | None = None,
    periods: Sequence[int] | None = None,
    scenario: str | None = None,
) -> tuple[list[str], list[Any]] | None:
    """Build common SQL WHERE clauses and params for bank-fact tables.

    Returns `None` when `banks` was supplied but matched no institution.
    """
    clauses: list[str] = []
    params: list[Any] = []

    explicit_agg = False
    if banks:
        bank_ids, explicit_agg = resolve_bank_ids(conn, banks)
        if not bank_ids:
            return None
        placeholders = ",".join("?" for _ in bank_ids)
        clauses.append(f"f.bank_id IN ({placeholders})")
        params.extend(bank_ids)

    if not explicit_agg:
        clauses.append("i.kind != 'aggregate'")

    if country:
        clauses.append("UPPER(i.country) = ?")
        params.append(country.strip().upper())

    if exercise:
        clauses.append("f.exercise = ?")
        params.append(exercise)

    if metrics:
        m_clean = [m.strip() for m in metrics if m.strip()]
        if m_clean:
            placeholders = ",".join("?" for _ in m_clean)
            clauses.append(f"f.item_code IN ({placeholders})")
            params.extend(m_clean)

    if periods:
        p_list = [int(p) for p in periods]
        placeholders = ",".join("?" for _ in p_list)
        clauses.append(f"f.period IN ({placeholders})")
        params.extend(p_list)

    if scenario:
        clauses.append("LOWER(f.scenario) = ?")
        params.append(scenario.strip().lower())

    return clauses, params


def query_transparency(
    conn: sqlite3.Connection,
    resolve_bank_ids: BankResolver,
    *,
    banks: Sequence[str] | None,
    country: str | None,
    metrics: Sequence[str] | None,
    exercise: str | None,
    periods: Sequence[int] | None,
    include_breakdowns: bool,
    sort_by: SortBy,
    limit: int,
) -> BankFactsResult:
    built = _build_fact_filters(
        conn,
        resolve_bank_ids,
        banks=banks,
        country=country,
        exercise=exercise,
        metrics=metrics,
        periods=periods,
    )
    if built is None:
        return _empty_result("transparency", exercise)
    clauses, params = built
    if not include_breakdowns:
        clauses.append("f.is_default_slice = 1")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_sql = (
        "ORDER BY ABS(f.amount) DESC, f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC"
        if sort_by == "amount_desc"
        else (
            "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, "
            "f.portfolio ASC, f.exposure ASC, f.assets_stages ASC"
        )
    )
    sql = f"""
        SELECT
            f.exercise, f.domain, f.bank_id, i.canonical_lei, i.name AS bank_name,
            i.country, f.period, f.item_code, m.label AS metric_label,
            m.template AS metric_template,
            f.assets_fv, f.assets_stages, f.exposure, f.fin_inst,
            f.portfolio, f.mkt_modprod, f.mkt_risk,
            f.amount, f.n_quarters, f.fin_year_end, f.is_default_slice
        FROM transparency_facts f
        JOIN institutions i ON i.bank_id = f.bank_id
        LEFT JOIN metrics m
          ON m.dataset = 'transparency'
         AND m.exercise = f.exercise
         AND m.item_code = f.item_code
        {where_sql}
        {order_sql}
        LIMIT ?
    """
    raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
    truncated = len(raw_rows) > limit
    kept = raw_rows[:limit]

    out_rows: list[BankFactRow] = []
    for r in kept:
        dims: dict[str, int] = {}
        for col in (
            "assets_fv",
            "assets_stages",
            "exposure",
            "fin_inst",
            "portfolio",
            "mkt_modprod",
            "mkt_risk",
        ):
            val = int(r[col])
            if val != 0:
                dims[col] = val
        out_rows.append(
            BankFactRow(
                exercise=str(r["exercise"]),
                dataset="transparency",
                bank_id=int(r["bank_id"]),
                canonical_lei=str(r["canonical_lei"] or ""),
                bank_name=str(r["bank_name"]),
                country=str(r["country"]),
                period=int(r["period"]),
                item_code=str(r["item_code"]),
                metric_label=(str(r["metric_label"]) if r["metric_label"] is not None else None),
                unit=_unit_of(r),
                domain=str(r["domain"]),
                value_num=float(r["amount"]) if r["amount"] is not None else None,
                n_quarters=int(r["n_quarters"]) if r["n_quarters"] is not None else None,
                fin_year_end=(int(r["fin_year_end"]) if r["fin_year_end"] is not None else None),
                is_default_slice=bool(int(r["is_default_slice"])),
                dimensions=dims if dims else None,
            )
        )
    return BankFactsResult(
        dataset="transparency",
        exercise=exercise,
        synced=True,
        returned=len(out_rows),
        truncated=truncated,
        rows=tuple(out_rows),
    )


def query_eba_st(
    conn: sqlite3.Connection,
    resolve_bank_ids: BankResolver,
    *,
    banks: Sequence[str] | None,
    country: str | None,
    metrics: Sequence[str] | None,
    exercise: str | None,
    periods: Sequence[int] | None,
    scenario: str | None,
    sort_by: SortBy,
    limit: int,
) -> BankFactsResult:
    built = _build_fact_filters(
        conn,
        resolve_bank_ids,
        banks=banks,
        country=country,
        exercise=exercise,
        metrics=metrics,
        periods=periods,
        scenario=scenario,
    )
    if built is None:
        return _empty_result("eba_stress_test", exercise)
    clauses, params = built

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_sql = (
        "ORDER BY ABS(f.value_num) DESC, f.exercise DESC, f.period DESC, i.name ASC, "
        "f.item_code ASC, f.scenario ASC"
        if sort_by == "amount_desc"
        else "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, f.scenario ASC"
    )
    sql = f"""
        SELECT
            f.exercise, f.bank_id, i.canonical_lei, i.name AS bank_name, i.country,
            f.period, f.item_code, m.label AS metric_label,
            m.template AS metric_template,
            f.scenario, f.value_num, f.value_text
        FROM eba_stress_test_facts f
        JOIN institutions i ON i.bank_id = f.bank_id
        LEFT JOIN metrics m
          ON m.dataset = 'eba_stress_test'
         AND m.exercise = f.exercise
         AND m.item_code = f.item_code
        {where_sql}
        {order_sql}
        LIMIT ?
    """
    raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
    truncated = len(raw_rows) > limit
    kept = raw_rows[:limit]

    out_rows = [
        BankFactRow(
            exercise=str(r["exercise"]),
            dataset="eba_stress_test",
            bank_id=int(r["bank_id"]),
            canonical_lei=str(r["canonical_lei"] or ""),
            bank_name=str(r["bank_name"]),
            country=str(r["country"]),
            period=int(r["period"]),
            item_code=str(r["item_code"]),
            metric_label=str(r["metric_label"]) if r["metric_label"] is not None else None,
            unit=_unit_of(r),
            scenario=str(r["scenario"]),
            value_num=float(r["value_num"]) if r["value_num"] is not None else None,
            value_text=str(r["value_text"]) if r["value_text"] is not None else None,
        )
        for r in kept
    ]
    return BankFactsResult(
        dataset="eba_stress_test",
        exercise=exercise,
        synced=True,
        returned=len(out_rows),
        truncated=truncated,
        rows=tuple(out_rows),
    )


def query_ssm_st(
    conn: sqlite3.Connection,
    resolve_bank_ids: BankResolver,
    normalize_name: Callable[[str], str],
    *,
    banks: Sequence[str] | None,
    country: str | None,
    exercise: str | None,
    limit: int,
) -> BankFactsResult:
    clauses: list[str] = []
    params: list[Any] = []

    if banks:
        bank_ids, _ = resolve_bank_ids(conn, banks)
        bank_or: list[str] = []
        if bank_ids:
            placeholders = ",".join("?" for _ in bank_ids)
            bank_or.append(f"s.bank_id IN ({placeholders})")
            params.extend(bank_ids)
        for raw in banks:
            norm = normalize_name(raw)
            if norm:
                bank_or.append("s.bank_key LIKE ?")
                params.append(f"%{norm}%")
        if not bank_or:
            return _empty_result("ssm_stress_test", exercise)
        clauses.append(f"({' OR '.join(bank_or)})")

    if country:
        clauses.append("UPPER(i.country) = ?")
        params.append(country.strip().upper())

    if exercise:
        clauses.append("s.exercise = ?")
        params.append(exercise)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT
            s.*, i.canonical_lei, i.country
        FROM ssm_stress_test s
        LEFT JOIN institutions i ON i.bank_id = s.bank_id
        {where_sql}
        ORDER BY s.exercise DESC, s.bank_name ASC
        LIMIT ?
    """
    raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
    truncated = len(raw_rows) > limit
    kept = raw_rows[:limit]

    out_rows = [
        BankFactRow(
            exercise=str(r["exercise"]),
            dataset="ssm_stress_test",
            bank_id=int(r["bank_id"]) if r["bank_id"] is not None else None,
            canonical_lei=(str(r["canonical_lei"]) if r["canonical_lei"] is not None else None),
            bank_name=str(r["bank_name"]),
            country=str(r["country"]) if r["country"] is not None else None,
            bank_key=str(r["bank_key"]),
            sample=str(r["sample"]) if r["sample"] is not None else None,
            max_cet1_depletion_fl=(
                str(r["max_cet1_depletion_fl"]) if r["max_cet1_depletion_fl"] is not None else None
            ),
            min_cet1_fl=str(r["min_cet1_fl"]) if r["min_cet1_fl"] is not None else None,
            min_lr_fl=str(r["min_lr_fl"]) if r["min_lr_fl"] is not None else None,
            max_cet1_depletion_tr=(
                str(r["max_cet1_depletion_tr"]) if r["max_cet1_depletion_tr"] is not None else None
            ),
            min_cet1_tr=str(r["min_cet1_tr"]) if r["min_cet1_tr"] is not None else None,
            min_lr_tr=str(r["min_lr_tr"]) if r["min_lr_tr"] is not None else None,
            cet1_ratio_start=(
                float(r["cet1_ratio_start"]) if r["cet1_ratio_start"] is not None else None
            ),
            crr3_effect_fl=(
                float(r["crr3_effect_fl"]) if r["crr3_effect_fl"] is not None else None
            ),
            crr3_effect_tr=(
                float(r["crr3_effect_tr"]) if r["crr3_effect_tr"] is not None else None
            ),
            cet1_capital_eur_mn=(
                float(r["cet1_capital_eur_mn"]) if r["cet1_capital_eur_mn"] is not None else None
            ),
            lr_start=float(r["lr_start"]) if r["lr_start"] is not None else None,
            nii_eur_mn=float(r["nii_eur_mn"]) if r["nii_eur_mn"] is not None else None,
            llp_eur_mn=float(r["llp_eur_mn"]) if r["llp_eur_mn"] is not None else None,
            pnl_eur_mn=float(r["pnl_eur_mn"]) if r["pnl_eur_mn"] is not None else None,
            delta_nii_pp=float(r["delta_nii_pp"]) if r["delta_nii_pp"] is not None else None,
            delta_llp_pp=float(r["delta_llp_pp"]) if r["delta_llp_pp"] is not None else None,
            delta_pnl_pp=float(r["delta_pnl_pp"]) if r["delta_pnl_pp"] is not None else None,
            llp_delta_sign=str(r["llp_delta_sign"]),
        )
        for r in kept
    ]
    return BankFactsResult(
        dataset="ssm_stress_test",
        exercise=exercise,
        synced=True,
        returned=len(out_rows),
        truncated=truncated,
        rows=tuple(out_rows),
    )


def query_sovereign_by_country(
    conn: sqlite3.Connection,
    resolve_bank_ids: BankResolver,
    *,
    banks: Sequence[str] | None,
    country: str | None,
    metrics: Sequence[str] | None,
    exercise: str | None,
    periods: Sequence[int] | None,
    counterparty_country: str | None,
    include_breakdowns: bool,
    sort_by: SortBy,
    limit: int,
) -> BankFactsResult:
    dim_labels, country_info, iso_to_code = load_dim_codes(conn, "te")
    built = _build_fact_filters(
        conn,
        resolve_bank_ids,
        banks=banks,
        country=country,
        exercise=exercise,
        metrics=metrics,
        periods=periods,
    )
    if built is None:
        return _empty_result("transparency", exercise)
    clauses, params = built

    if not include_breakdowns:
        clauses.append("f.maturity = 8")

    if counterparty_country is not None:
        cc = resolve_counterparty_country_code(counterparty_country, iso_to_code, country_info)
        if cc is None:
            return _empty_result("transparency", exercise)
        clauses.append("f.country_code = ?")
        params.append(cc)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_sql = (
        "ORDER BY ABS(f.amount) DESC, f.exercise DESC, f.period DESC, i.name ASC, "
        "f.item_code ASC, f.country_code ASC"
        if sort_by == "amount_desc"
        else (
            "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, "
            "f.country_code ASC, f.maturity ASC, f.accounting_portfolio ASC"
        )
    )
    sql = f"""
        SELECT
            f.exercise, f.bank_id, i.canonical_lei, i.name AS bank_name, i.country,
            f.period, f.item_code, m.label AS metric_label,
            m.template AS metric_template,
            f.country_code, f.maturity, f.accounting_portfolio, f.amount
        FROM transparency_sovereign_facts f
        JOIN institutions i ON i.bank_id = f.bank_id
        LEFT JOIN metrics m
          ON m.dataset = 'transparency'
         AND m.exercise = f.exercise
         AND m.item_code = f.item_code
        {where_sql}
        {order_sql}
        LIMIT ?
    """
    raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
    truncated = len(raw_rows) > limit
    kept = raw_rows[:limit]

    out_rows: list[BankFactRow] = []
    for r in kept:
        cc_int = int(r["country_code"])
        mat_int = int(r["maturity"])
        ap_int = int(r["accounting_portfolio"])
        dims: dict[str, int] = {
            "country_code": cc_int,
            "maturity": mat_int,
        }
        if ap_int != 0:
            dims["accounting_portfolio"] = ap_int

        labels_out: dict[str, str] = {}
        c_lbl, c_iso = country_info.get(str(cc_int), (str(cc_int), None))
        labels_out["country"] = c_lbl
        if c_iso:
            labels_out["country_iso"] = c_iso
        labels_out["maturity"] = dim_labels.get(("maturity", str(mat_int)), str(mat_int))
        if ap_int != 0:
            labels_out["accounting_portfolio"] = dim_labels.get(
                ("accounting_portfolio", str(ap_int)), str(ap_int)
            )

        out_rows.append(
            BankFactRow(
                exercise=str(r["exercise"]),
                dataset="transparency",
                bank_id=int(r["bank_id"]),
                canonical_lei=str(r["canonical_lei"] or ""),
                bank_name=str(r["bank_name"]),
                country=str(r["country"]),
                period=int(r["period"]),
                item_code=str(r["item_code"]),
                metric_label=(str(r["metric_label"]) if r["metric_label"] is not None else None),
                unit=_unit_of(r),
                domain="sov",
                value_num=float(r["amount"]) if r["amount"] is not None else None,
                dimensions=dims,
                dimension_labels=labels_out,
            )
        )
    return BankFactsResult(
        dataset="transparency",
        exercise=exercise,
        synced=True,
        returned=len(out_rows),
        truncated=truncated,
        rows=tuple(out_rows),
    )


def query_credit_breakdown(
    conn: sqlite3.Connection,
    resolve_bank_ids: BankResolver,
    *,
    breakdown: BreakdownPreset,
    banks: Sequence[str] | None,
    country: str | None,
    metrics: Sequence[str] | None,
    exercise: str | None,
    periods: Sequence[int] | None,
    counterparty_country: str | None,
    include_breakdowns: bool,
    sort_by: SortBy,
    limit: int,
) -> BankFactsResult:
    dim_labels, country_info, iso_to_code = load_dim_codes(conn, "te")
    built = _build_fact_filters(
        conn,
        resolve_bank_ids,
        banks=banks,
        country=country,
        exercise=exercise,
        metrics=metrics,
        periods=periods,
    )
    if built is None:
        return _empty_result("transparency", exercise)
    clauses, params = built

    if counterparty_country is not None:
        cc = resolve_counterparty_country_code(counterparty_country, iso_to_code, country_info)
        if cc is None:
            return _empty_result("transparency", exercise)
        clauses.append("f.country_code = ?")
        params.append(cc)

    if breakdown == "npe_by_status":
        clauses.append("f.perf_status IN (1, 2)")
    elif breakdown == "nace":
        clauses.append("f.nace_code != 0")
    elif breakdown == "credit_by_exposure" and not include_breakdowns:
        clauses.append("f.nace_code = 0")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    # Preserve Performing + Non-Performing pairing order on npe_by_status so npl_ratio is never broken
    order_sql = (
        "ORDER BY ABS(f.amount) DESC, f.exercise DESC, f.period DESC, i.name ASC, "
        "f.item_code ASC, f.exposure ASC, f.nace_code ASC"
        if (sort_by == "amount_desc" and breakdown != "npe_by_status")
        else (
            "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, "
            "f.portfolio ASC, f.exposure ASC, f.country_code ASC, "
            "f.status ASC, f.nace_code ASC, f.perf_status ASC"
        )
    )
    sql = f"""
        SELECT
            f.exercise, f.bank_id, i.canonical_lei, i.name AS bank_name, i.country,
            f.period, f.item_code, m.label AS metric_label,
            m.template AS metric_template,
            f.portfolio, f.country_code, f.exposure, f.status,
            f.perf_status, f.nace_code, f.country_rank, f.amount
        FROM transparency_credit_facts f
        JOIN institutions i ON i.bank_id = f.bank_id
        LEFT JOIN metrics m
          ON m.dataset = 'transparency'
         AND m.exercise = f.exercise
         AND m.item_code = f.item_code
        {where_sql}
        {order_sql}
        LIMIT ?
    """
    raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
    truncated = len(raw_rows) > limit
    kept = raw_rows[:limit]

    # Precompute NPL ratio for npe_by_status when both performing (1) & non-performing (2) exist
    npl_ratio_by_slice: dict[tuple[Any, ...], float] = {}
    npl_ratio_by_bpi: dict[tuple[Any, ...], float] = {}
    npl_formula = "non_performing / (performing + non_performing)"
    if breakdown == "npe_by_status":
        by_slice: dict[tuple[Any, ...], dict[int, float]] = {}
        by_bpi: dict[tuple[Any, ...], dict[int, float]] = {}
        for r in kept:
            if r["amount"] is None:
                continue
            ps = int(r["perf_status"])
            amt = float(r["amount"])
            s_key = (
                str(r["exercise"]),
                int(r["bank_id"]),
                int(r["period"]),
                str(r["item_code"]),
                int(r["portfolio"]),
                int(r["country_code"]),
                int(r["exposure"]),
                int(r["status"]),
                int(r["nace_code"]),
            )
            by_slice.setdefault(s_key, {})[ps] = amt
            bpi_key = (
                str(r["exercise"]),
                int(r["bank_id"]),
                int(r["period"]),
                str(r["item_code"]),
            )
            by_bpi.setdefault(bpi_key, {})[ps] = by_bpi.get(bpi_key, {}).get(ps, 0.0) + amt

        for s_key, vals in by_slice.items():
            if 1 in vals and 2 in vals and (vals[1] + vals[2]) > 0:
                npl_ratio_by_slice[s_key] = vals[2] / (vals[1] + vals[2])
        for bpi_key, vals in by_bpi.items():
            if 1 in vals and 2 in vals and (vals[1] + vals[2]) > 0:
                npl_ratio_by_bpi[bpi_key] = vals[2] / (vals[1] + vals[2])

    out_rows: list[BankFactRow] = []
    any_npl_computed = False
    for r in kept:
        port_int = int(r["portfolio"])
        cc_int = int(r["country_code"])
        exp_int = int(r["exposure"])
        stat_int = int(r["status"])
        ps_int = int(r["perf_status"])
        nace_int = int(r["nace_code"])

        dims: dict[str, int] = {}
        labels_out: dict[str, str] = {}

        if port_int != 0 or breakdown == "credit_by_exposure":
            dims["portfolio"] = port_int
            labels_out["portfolio"] = dim_labels.get(("portfolio", str(port_int)), str(port_int))
        if exp_int != 0 or breakdown == "credit_by_exposure":
            dims["exposure"] = exp_int
            labels_out["exposure"] = dim_labels.get(("exposure", str(exp_int)), str(exp_int))
        if cc_int != 0 or breakdown == "credit_by_exposure":
            dims["country_code"] = cc_int
            c_lbl, c_iso = country_info.get(str(cc_int), (str(cc_int), None))
            labels_out["country"] = c_lbl
            if c_iso:
                labels_out["country_iso"] = c_iso
        if stat_int != 0 or breakdown == "npe_by_status":
            dims["status"] = stat_int
            labels_out["status"] = dim_labels.get(("status", str(stat_int)), str(stat_int))
        if ps_int != 0 or breakdown == "npe_by_status":
            dims["perf_status"] = ps_int
            labels_out["perf_status"] = dim_labels.get(("perf_status", str(ps_int)), str(ps_int))
        if nace_int != 0:
            dims["nace_code"] = nace_int
            labels_out["nace"] = dim_labels.get(("nace_codes", str(nace_int)), str(nace_int))

        row_npl: float | None = None
        row_formula: str | None = None
        if breakdown == "npe_by_status":
            s_key = (
                str(r["exercise"]),
                int(r["bank_id"]),
                int(r["period"]),
                str(r["item_code"]),
                port_int,
                cc_int,
                exp_int,
                stat_int,
                nace_int,
            )
            bpi_key = (
                str(r["exercise"]),
                int(r["bank_id"]),
                int(r["period"]),
                str(r["item_code"]),
            )
            row_npl = npl_ratio_by_slice.get(s_key, npl_ratio_by_bpi.get(bpi_key))
            if row_npl is not None:
                row_formula = npl_formula
                any_npl_computed = True

        out_rows.append(
            BankFactRow(
                exercise=str(r["exercise"]),
                dataset="transparency",
                bank_id=int(r["bank_id"]),
                canonical_lei=str(r["canonical_lei"] or ""),
                bank_name=str(r["bank_name"]),
                country=str(r["country"]),
                period=int(r["period"]),
                item_code=str(r["item_code"]),
                metric_label=(str(r["metric_label"]) if r["metric_label"] is not None else None),
                unit=_unit_of(r),
                domain="cre",
                value_num=float(r["amount"]) if r["amount"] is not None else None,
                dimensions=dims if dims else None,
                dimension_labels=labels_out if labels_out else None,
                npl_ratio=row_npl,
                npl_ratio_formula=row_formula,
            )
        )
    notes = f"npl_ratio = {npl_formula}" if any_npl_computed else None
    return BankFactsResult(
        dataset="transparency",
        exercise=exercise,
        synced=True,
        returned=len(out_rows),
        truncated=truncated,
        rows=tuple(out_rows),
        notes=notes,
    )


def query_st_credit_by_stage(
    conn: sqlite3.Connection,
    resolve_bank_ids: BankResolver,
    *,
    banks: Sequence[str] | None,
    country: str | None,
    metrics: Sequence[str] | None,
    exercise: str | None,
    periods: Sequence[int] | None,
    scenario: str | None,
    counterparty_country: str | None,
    sort_by: SortBy,
    limit: int,
) -> BankFactsResult:
    dim_labels, country_info, iso_to_code = load_dim_codes(conn, "st")
    built = _build_fact_filters(
        conn,
        resolve_bank_ids,
        banks=banks,
        country=country,
        exercise=exercise,
        metrics=metrics,
        periods=periods,
        scenario=scenario,
    )
    if built is None:
        return _empty_result("eba_stress_test", exercise)
    clauses, params = built

    if counterparty_country is not None:
        cc = resolve_counterparty_country_code(counterparty_country, iso_to_code, country_info)
        if cc is None:
            return _empty_result("eba_stress_test", exercise)
        clauses.append("f.country_code = ?")
        params.append(cc)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    order_sql = (
        "ORDER BY ABS(f.amount) DESC, f.exercise DESC, f.period DESC, i.name ASC, "
        "f.item_code ASC, f.approach ASC, f.scenario ASC"
        if sort_by == "amount_desc"
        else (
            "ORDER BY f.exercise DESC, f.period DESC, i.name ASC, f.item_code ASC, "
            "f.approach ASC, f.scenario ASC, f.ifrs9_stage ASC, "
            "f.exposure ASC, f.country_code ASC, f.perf_status ASC"
        )
    )
    sql = f"""
        SELECT
            f.exercise, f.bank_id, i.canonical_lei, i.name AS bank_name, i.country,
            f.period, f.item_code, m.label AS metric_label,
            m.template AS metric_template,
            f.approach, f.scenario, f.portfolio, f.ifrs9_stage,
            f.exposure, f.country_code, f.perf_status, f.country_rank, f.amount
        FROM eba_stress_credit_facts f
        JOIN institutions i ON i.bank_id = f.bank_id
        LEFT JOIN metrics m
          ON m.dataset = 'eba_stress_test'
         AND m.exercise = f.exercise
         AND m.item_code = f.item_code
        {where_sql}
        {order_sql}
        LIMIT ?
    """
    raw_rows = conn.execute(sql, [*params, limit + 1]).fetchall()
    truncated = len(raw_rows) > limit
    kept = raw_rows[:limit]

    out_rows: list[BankFactRow] = []
    for r in kept:
        approach = str(r["approach"])
        port_int = int(r["portfolio"])
        stage_int = int(r["ifrs9_stage"])
        exp_int = int(r["exposure"])
        cc_int = int(r["country_code"])
        ps_int = int(r["perf_status"])

        dims: dict[str, int] = {
            "ifrs9_stage": stage_int,
            "exposure": exp_int,
            "perf_status": ps_int,
        }
        if port_int != 0:
            dims["portfolio"] = port_int
        if cc_int != 0:
            dims["country_code"] = cc_int

        labels_out: dict[str, str] = {
            "approach": approach,
            "ifrs9_stage": dim_labels.get(("ifrs9_stages", str(stage_int)), str(stage_int)),
            "exposure": dim_labels.get(("exposure", str(exp_int)), str(exp_int)),
            "perf_status": dim_labels.get(("perf_status", str(ps_int)), str(ps_int)),
        }
        if port_int != 0:
            labels_out["portfolio"] = dim_labels.get(("portfolio", str(port_int)), str(port_int))
        if cc_int != 0:
            c_lbl, c_iso = country_info.get(str(cc_int), (str(cc_int), None))
            labels_out["country"] = c_lbl
            if c_iso:
                labels_out["country_iso"] = c_iso

        out_rows.append(
            BankFactRow(
                exercise=str(r["exercise"]),
                dataset="eba_stress_test",
                bank_id=int(r["bank_id"]),
                canonical_lei=str(r["canonical_lei"] or ""),
                bank_name=str(r["bank_name"]),
                country=str(r["country"]),
                period=int(r["period"]),
                item_code=str(r["item_code"]),
                metric_label=(str(r["metric_label"]) if r["metric_label"] is not None else None),
                unit=_unit_of(r),
                domain=approach,
                scenario=str(r["scenario"]),
                value_num=float(r["amount"]) if r["amount"] is not None else None,
                dimensions=dims,
                dimension_labels=labels_out,
            )
        )
    return BankFactsResult(
        dataset="eba_stress_test",
        exercise=exercise,
        synced=True,
        returned=len(out_rows),
        truncated=truncated,
        rows=tuple(out_rows),
    )
