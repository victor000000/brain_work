import pytest

from core.scope import classify_leaf, dispatch_block_reason, known_out_of_scope_fields, validate_expression

_ATOM_SETTINGS = {"region": "USA", "universe": "TOP1000", "delay": 1, "language": "FASTEXPR"}
_ATOM_CLASS = [{"id": "DATA_USAGE:SINGLE_DATA_SET"}]


def test_consensus_field_is_not_pv():
    # pv87 prefix, analyst meaning: must NOT be treated as price/volume.
    assert classify_leaf("pv87_ebt_normalized_consensus_high_scale") == "analyst"
    assert classify_leaf("pv87_revenue_consensus_median_scale") == "analyst"


def test_consensus_expression_is_a_violation():
    v = validate_expression("group_zscore(pv87_ebt_normalized_consensus_high_scale, sector)")
    assert v["status"] == "violation"
    assert "pv87_ebt_normalized_consensus_high_scale" in v["blocked"]


def test_estimate_suffix_is_analyst():
    assert classify_leaf("pv87_eps_estimate_scale") == "analyst"


@pytest.mark.parametrize(
    "field",
    [
        "ibes_pre_group7_signal_8",
        "ibes_gps_group7_signal_8",
        "pv20_sal_indicator_n_feature7",
        "pv20_opr_indicator_3_feature7",
    ],
)
def test_pv20_ibes_predictions_are_excluded(field):
    assert classify_leaf(field) == "analyst"
    assert known_out_of_scope_fields([field]) == [field]
    assert validate_expression(f"rank({field})")["blocked"] == [field]


@pytest.mark.parametrize(
    "field", ["pv37_is_a_fundamental_entry_dt", "pv37_intfv_all_ilti", "pv20_ard_tot_liab_and_shareholder_eqy_1625"]
)
def test_catalog_fundamental_field_is_excluded_from_physical_pv(field):
    assert classify_leaf(field) == "fundamental"
    assert validate_expression(f"rank({field})")["blocked"] == [field]


@pytest.mark.parametrize("field", ["pv37_exchange_country_di", "pv37_geographic_region_di"])
def test_geographic_indicator_is_excluded_as_numeric_input(field):
    assert classify_leaf(field) == "classifier"
    assert validate_expression(f"ts_zscore({field}, 63)")["blocked"] == [field]


@pytest.mark.parametrize(
    "field",
    ["pv37_drai_decile", "pv37_drai_decile_di", "pv37_drai_decile_within_country_di", "pv37_drai_decile_within_sector"],
)
def test_drai_decile_is_excluded_as_numeric_input(field):
    assert classify_leaf(field) == "classifier"
    assert known_out_of_scope_fields(["pv37_volume_1430", field]) == [field]


@pytest.mark.parametrize(
    "field",
    [
        "pv96_figi_map",
        "pv96_ticketmap",
        "pv96_esd",
        "pv96_bbg_dvd_cash_qerf_pc",
        "pv96_bbg_dvd_cash_cr_dt",
        "opt6_divfreq",
        "pv96_bbg_dvd_cash_cpd",
        "pv96_eq_dvd_cash_cr_dt",
        "pv96_eq_dvd_cash_pyt_dvd_pc",
        "pv96_acquisition_pmoc_bb_di_pc",
        "pv96_acquisition_status",
        "pv96_bbg_companyid_bbidcompanymap",
        "pv96_ddt",
        "pv96_dvd_cash_status",
        "pv96_td_xe_dvd",
        "pv96_ycnrc_dvd",
    ],
)
def test_reference_data_is_excluded_as_numeric_input(field):
    assert validate_expression(f"rank({field})")["blocked"] == [field]


def test_merger_status_is_excluded_without_blocking_measured_returns():
    assert known_out_of_scope_fields(["pv96_acquisition_cp_stat", "pv20_returns10_1660"]) == [
        "pv96_acquisition_cp_stat"
    ]


def test_pv96_dividend_amounts_are_distinct_from_reference_fields():
    assert not known_out_of_scope_fields(["pv96_bbg_dvd_cash_cg_amt", "pv96_eq_dvd_cash_cg_amt", "pv96_ds12mnet"])


@pytest.mark.parametrize("field", ["pv173_ranksatlas_unit_name", "pv173_zscoresatlas_unit_name"])
def test_atlas_unit_name_is_excluded_after_vector_aggregation(field):
    assert known_out_of_scope_fields([field]) == [field]
    assert validate_expression(f"rank(vec_avg({field}))")["blocked"] == [field]


def test_pv173_bond_return_remains_a_price_measurement():
    assert classify_leaf("pv173_rawratios_bondreturn20deqwt") == "pv"


@pytest.mark.parametrize(
    "field",
    [
        "pv87_prv2_weightedavg20_topic_event_sentiment_score_business",
        "pv87_v2_weightedavg20_group_css_price_targets",
        "pv87_v2_weightedavg60_topic_nip_business",
    ],
)
def test_pv_catalog_news_sentiment_is_excluded(field):
    assert classify_leaf(field) == "news"
    assert validate_expression(f"rank({field})")["blocked"] == [field]


@pytest.mark.parametrize("field", ["opt6_beta1m", "opt6_beta1y"])
def test_option_catalog_stock_market_beta_is_excluded(field):
    assert classify_leaf(field) == "risk"
    assert validate_expression(f"rank({field})")["blocked"] == [field]


@pytest.mark.parametrize(
    "field",
    [
        "idiosyncratic_return_fraction",
        "pv47_spret",
        "pv47_d1_spret",
        "pv47_for_statssimple_only_spret",
        "pv47_v21_for_statssimple_only_spret",
    ],
)
def test_risk_model_specific_return_is_excluded(field):
    assert classify_leaf(field) == "risk"
    assert known_out_of_scope_fields([field]) == [field]


def test_genuine_pv_leaf_still_permitted():
    v = validate_expression("rank(volume / ts_mean(volume, 20))")
    assert v["status"] == "ok"
    assert v["permitted"] == ["volume"]


def test_pv_spread_field_still_permitted():
    assert classify_leaf("pv106_spreadbp") == "pv"
    assert validate_expression("rank(pv106_spreadbp)")["status"] == "ok"


@pytest.mark.parametrize(
    "field",
    [
        "average_spread_slippage",
        "aggregated_slippage_metric",
        "korean_market_slippage",
        "group_buy_slippage",
        "group_slippage_estimate",
        "alternative_slippage_035",
        "alternative_slippage_2_2",
        "slippage_at_spread_12_542",
        "slippage_at_spread_35",
        "slippage_commission_2022",
        "slippage_estimate_6d",
        "transaction_cost_median",
        "transaction_cost_percentile_10",
    ],
)
def test_modeled_execution_cost_is_outside_physical_pv_scope(field):
    assert classify_leaf(field) == "execution_cost_model"
    assert validate_expression(f"rank({field})")["blocked"] == [field]


def test_observed_intraday_slippage_remains_permitted_with_exact_metadata():
    field = "max_slippage_60m_pre_close_2"
    assert not known_out_of_scope_fields([field])
    assert validate_expression(f"rank({field})", resolver=lambda _: "pv")["status"] == "ok"


def test_option_leaf_still_permitted():
    assert validate_expression("rank(implied_volatility)")["status"] == "ok"


def test_option_dataset_takeover_flag_is_outside_scope():
    fields = {"opt6_correletf1m", "takeover_event_flag"}
    assert known_out_of_scope_fields(fields) == ["takeover_event_flag"]


def test_pv20_catalog_dataset_score_is_outside_scope():
    fields = {"pv20_mktcap_1963", "pv20_score_1966"}
    assert known_out_of_scope_fields(fields) == ["pv20_score_1966"]


@pytest.mark.parametrize("prefix", ["pv87", "opt3"])
@pytest.mark.parametrize(
    ("suffix", "category"),
    [
        ("eps_forward", "analyst"),
        ("normalized_eps", "analyst"),
        ("ebit_normalized_scale", "fundamental"),
        ("ebt_actual_scale", "fundamental"),
        ("total_assets_scale", "fundamental"),
        ("total_assets", "fundamental"),
    ],
)
def test_semantic_tokens_override_dataset_prefix(prefix, suffix, category):
    field = f"{prefix}_{suffix}"
    assert classify_leaf(field) == category
    verdict = validate_expression(f"rank({field})")
    assert verdict["status"] == "violation"
    assert verdict["blocked"] == [field]
    assert dispatch_block_reason(verdict) is not None


@pytest.mark.parametrize("field", ["pv106_steps_count", "pv106_ebitwise", "opt3_epslike", "pv106_assetsproxy"])
def test_semantic_tokens_do_not_match_inside_longer_words(field):
    assert validate_expression(f"rank({field})")["status"] == "ok"


@pytest.mark.parametrize("field", ["pv87_eps_forward", "pv87_total_assets_scale", "ibes_pre_group7_signal_8"])
def test_submission_refuses_semantic_violation_before_mutation(field, monkeypatch):
    from types import SimpleNamespace

    from core.db import connect, init_tables
    from runner.submit import flow

    conn = connect(":memory:")
    try:
        init_tables(conn)
        conn.execute("INSERT INTO alpha_results (alpha_id,status,raw_json) VALUES ('scope-test','UNSUBMITTED','{}')")
        conn.commit()
        payload = {
            "regular": {"code": f"rank({field})"},
            "classifications": _ATOM_CLASS,
            "settings": _ATOM_SETTINGS,
        }
        session = SimpleNamespace(get=lambda *args, **kwargs: SimpleNamespace(status_code=200, json=lambda: payload))
        monkeypatch.setattr(flow, "validate_atom_sources", lambda *a: {field})
        monkeypatch.setattr(flow, "ensure_description", lambda *args: pytest.fail("scope violation reached PATCH"))
        monkeypatch.setattr(flow, "try_submit", lambda *args: pytest.fail("scope violation reached POST"))
        assert flow.check_and_submit(session, conn, "scope-test") == "SCOPE_BLOCKED"
        assert (
            conn.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name='submission_requests'"
            ).fetchone()[0]
            == 0
        )
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("status", "classifications", "expected"),
    [
        (200, [{"id": "DATA_USAGE:SINGLE_DATA_SET"}], "ALREADY_SUBMITTED"),
        (200, [{"id": "DATA_USAGE:MULTI_DATA_SET"}], "SCOPE_BLOCKED"),
        (200, None, "CHECK_INCOMPLETE"),
        (200, [{"name": "Single Data Set Alpha"}], "CHECK_INCOMPLETE"),
        (503, [{"id": "DATA_USAGE:SINGLE_DATA_SET"}], "CHECK_INCOMPLETE"),
    ],
)
def test_new_submission_requires_native_atom_evidence(status, classifications, expected, monkeypatch):
    from types import SimpleNamespace

    from core.db import connect, init_tables
    from runner.submit import flow

    with connect(":memory:") as conn:
        init_tables(conn)
        conn.execute("INSERT INTO alpha_results (alpha_id,status) VALUES ('atom-test','UNSUBMITTED')")
        payload = {
            "regular": {"code": "rank(close / vwap)"},
            "classifications": classifications,
            "settings": _ATOM_SETTINGS,
        }
        monkeypatch.setattr(flow, "validate_atom_sources", lambda *a: {"close", "vwap"})
        session = SimpleNamespace(get=lambda *a, **k: SimpleNamespace(status_code=status, json=lambda: payload))
        mutations = []
        monkeypatch.setattr(flow, "ensure_description", lambda *a: mutations.append("description"))
        monkeypatch.setattr(flow, "try_submit", lambda *a: (mutations.append("submit") or 403, "ALREADY_SUBMITTED"))

        assert flow.check_and_submit(session, conn, "atom-test") == expected
        assert mutations == (["description", "submit"] if expected == "ALREADY_SUBMITTED" else [])
        if expected == "CHECK_INCOMPLETE":
            assert conn.execute("SELECT count(*) FROM alpha_check_summary").fetchone() == (0,)
            assert conn.execute("SELECT attempts FROM check_deferrals WHERE alpha_id='atom-test'").fetchone() == (1,)
