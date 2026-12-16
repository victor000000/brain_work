"""Stage-aware cell reward (design 2026-11-05, P1).

Headline yield rewarded producing alphas; this rewards converting them.
"""

import json

from generator.diversity_picker import stage_yield


class FakeConn:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql):
        class R:
            def __init__(self, rows):
                self._rows = rows

            def fetchall(self):
                return self._rows

        return R(self._rows)


def test_an_unseen_cell_gets_the_prior_not_zero():
    assert stage_yield.stage_rate({}, ("USA", 1)) == stage_yield.PRIOR_ACCEPTED


def test_funnel_counts_the_stages():
    rows = [
        ("USA", 1, json.dumps(["pv"]), "SUBMITTED", 1),  # admissible, qualified, accepted
        ("USA", 1, json.dumps(["pv"]), "UNSUBMITTED", 1),  # admissible, qualified
        ("USA", 1, json.dumps(["analyst"]), "REJECTED", 0),  # out of scope, terminal
        ("EUR", 1, json.dumps(["option"]), "UNSUBMITTED", 0),
    ]
    f = stage_yield.cell_funnel(FakeConn(rows))
    assert f[("USA", 1)] == {"requested": 3, "terminal": 2, "admissible": 2, "qualified": 2, "accepted": 1}
    assert f[("EUR", 1)]["requested"] == 1


def test_out_of_scope_categories_are_not_admissible():
    assert stage_yield._in_scope_categories(json.dumps(["pv", "option"])) is True
    assert stage_yield._in_scope_categories(json.dumps(["pv-price-volume"])) is True
    assert stage_yield._in_scope_categories(json.dumps(["pv", "risk"])) is False
    assert stage_yield._in_scope_categories("") is False


def test_stage_rate_rewards_conversion():
    good = {("A", 1): {"requested": 10, "accepted": 3, "terminal": 10, "admissible": 10, "qualified": 5}}
    bad = {("B", 1): {"requested": 10, "accepted": 0, "terminal": 10, "admissible": 10, "qualified": 0}}
    assert stage_yield.stage_rate(good, ("A", 1)) > stage_yield.stage_rate(bad, ("B", 1))


def test_missing_tables_degrade_to_empty_funnel():
    class Boom:
        def execute(self, sql):
            raise RuntimeError("no such table")

    assert stage_yield.cell_funnel(Boom()) == {}


def test_describe_lists_every_cell():
    f = {("USA", 1): {"requested": 4, "terminal": 2, "admissible": 3, "qualified": 1, "accepted": 1}}
    text = stage_yield.describe(f)
    assert "USA/d1" in text and "requested=4" in text and "accepted=1" in text


def test_picker_modifier_is_neutral_without_a_connection(monkeypatch):
    from generator.diversity_picker import pyramid3

    monkeypatch.setattr(pyramid3._stage_modifier, "_conn", None, raising=False)
    eligible = [((("USA", 1, "pv", 0.5)), [("USA", "TOP3000", 1)])]
    assert pyramid3._stage_modifier(eligible) == {}


def test_picker_modifier_is_clamped(monkeypatch):
    from generator.diversity_picker import pyramid3

    class C:
        pass

    def fake_funnel(conn):
        return {("USA", 1): {"requested": 1, "accepted": 1, "terminal": 1, "admissible": 1, "qualified": 1}}

    monkeypatch.setattr(stage_yield, "cell_funnel", fake_funnel)
    monkeypatch.setattr(stage_yield, "stage_rate", lambda f, c: 1.0)
    monkeypatch.setattr(pyramid3._stage_modifier, "_conn", C(), raising=False)
    eligible = [(("USA", 1, "pv", 0.5), [("USA", "TOP3000", 1)])]
    mods = pyramid3._stage_modifier(eligible)
    assert mods[("USA", 1)] == pyramid3.STAGE_MODIFIER_MAX
