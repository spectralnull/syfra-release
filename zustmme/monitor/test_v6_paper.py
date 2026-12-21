import unittest

import paper
import paper_orders
import sweep_v6
from research_profile import DEFAULT_PROFILE, V6_PRESET, campaign_id, normalize_profile
from test_shared_entries import CATALOG, spec


class Approval(unittest.TestCase):
    def test_revalidates_sample_rule_ast_and_bracket(self):
        profile = normalize_profile(
            dict(
                DEFAULT_PROFILE,
                preset=V6_PRESET,
                minClosedTrades=5,
                paperExecution=dict(entryMode="market", exitMode="market"),
            )
        )
        ident = campaign_id(CATALOG, profile)
        for hold in (8, 16, None):
            row = dict(
                spec(),
                campaign_id=ident,
                rule_version=V6_PRESET,
                preset=V6_PRESET,
                hold_bars=hold,
                trades=5,
                paper_execution=profile["paperExecution"],
                observe_v6b=False,
                rule_hash=sweep_v6.rule_hash(),
            )
            model = sweep_v6.strategy(row["symbol"], hold, profile["fixedQuoteUsdt"])
            row.update(strategy_def=model.model_dump(mode="json"), strategy_id=model.name)
            if hold is None:
                row.update(exit_mode=paper_orders.BRACKET, risk_multiple=3)
            self.assertTrue(paper.approval(row, ident, profile))
            for change in (
                dict(trades=4),
                dict(observe_v6b=True),
                dict(strategy_def=spec()["strategy_def"]),
                dict(rule_hash="fake"),
                dict(rule_version=DEFAULT_PROFILE["preset"]),
                dict(exit_mode="sweep_wick_3r"),
                dict(paper_execution=None),
            ):
                self.assertFalse(paper.approval(dict(row, **change), ident, profile))
