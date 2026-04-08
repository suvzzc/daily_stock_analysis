# -*- coding: utf-8 -*-
"""
Unit tests for OTC fund decision layer (pure functions).
"""

import os
import sys
import unittest

import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from data_provider.cn_index_fetcher import normalize_index_symbol
from data_provider.otc_fund_analytics import (
    compute_nav_risk_metrics,
    compute_price_position,
    holding_concentration_metrics,
    industry_concentration_hhi,
    risk_level_from_metrics,
    triple_validation_summary,
)
from data_provider.otc_fund_metadata import classify_fund_route, parse_benchmark_index
from data_provider.sector_index_fetcher import match_registry_symbol_by_keywords


class TestOtcFundDecisionPure(unittest.TestCase):
    def test_classify_fund_route_index_linked(self) -> None:
        route = classify_fund_route(
            fund_name="XX指数联接C",
            fund_full_name="XX指数联接基金",
            type_desc="指数型基金",
        )
        self.assertEqual(route, "index_linked")

    def test_classify_fund_route_bond_money(self) -> None:
        route = classify_fund_route(
            fund_name="XX纯债C",
            fund_full_name="XX纯债债券型证券投资基金",
            type_desc="债券型基金",
        )
        self.assertEqual(route, "bond_money")

    def test_classify_fund_route_active(self) -> None:
        route = classify_fund_route(
            fund_name="中航机遇领航混合C",
            fund_full_name="中航机遇领航混合型证券投资基金",
            type_desc="混合型基金",
        )
        self.assertEqual(route, "active_equity")

    def test_normalize_index_symbol_basic(self) -> None:
        self.assertEqual(normalize_index_symbol("000300"), "sh000300")
        self.assertEqual(normalize_index_symbol("sh000905"), "sh000905")
        self.assertEqual(normalize_index_symbol("sz399006"), "sz399006")

    def test_parse_benchmark_index_hs300(self) -> None:
        out = parse_benchmark_index("沪深300指数收益率（按日）")
        self.assertIsNotNone(out)
        self.assertEqual(out["symbol"], "sh000300")

    def test_parse_benchmark_index_csi500(self) -> None:
        out = parse_benchmark_index("中证500指数收益率")
        self.assertIsNotNone(out)
        self.assertEqual(out["symbol"], "sh000905")

    def test_registry_match_cpo(self) -> None:
        hits = match_registry_symbol_by_keywords(["CPO概念", "5G概念"], top_k=2)
        self.assertTrue(len(hits) >= 1)
        self.assertEqual(hits[0].get("symbol"), "BK1128")

    def test_registry_match_index_linked_semiconductor(self) -> None:
        # Index-linked funds should match tracked index by name/benchmark keywords without holdings aggregation.
        hits = match_registry_symbol_by_keywords(["华夏半导体材料设备ETF联接C", "业绩比较基准: 半导体"], top_k=2)
        self.assertTrue(len(hits) >= 1)
        self.assertEqual(hits[0].get("symbol"), "H30184.CSI")

    def test_compute_price_position_increasing_series(self) -> None:
        close = pd.Series(list(range(1, 101)))
        df = pd.DataFrame({"close": close})
        res = compute_price_position(df["close"], years=1)
        self.assertIn(res["band"], {"低估", "合理", "高估"})
        self.assertIsInstance(res["percentile"], (float, type(None)))

    def test_compute_nav_risk_metrics_exists(self) -> None:
        dates = pd.date_range("2024-01-01", periods=60, freq="B")
        # Synthetic nav curve with mild drawdown
        vals = [1.0 + i * 0.002 for i in range(30)] + [1.05 - i * 0.001 for i in range(30)]
        nav_df = pd.DataFrame({"date": dates, "value": vals})
        out = compute_nav_risk_metrics(nav_df)
        self.assertIn("max_drawdown", out)
        self.assertIn("volatility_annualized", out)
        self.assertTrue(out["volatility_annualized"] is None or isinstance(out["volatility_annualized"], float))

    def test_risk_level_from_metrics(self) -> None:
        rk = risk_level_from_metrics(mdd=-0.3, vol_ann=0.4, concentration=0.6)
        self.assertEqual(rk["risk_level"], "高")
        self.assertTrue(len(rk["reasons"]) >= 1)

    def test_triple_validation_summary_empty_nav(self) -> None:
        res = triple_validation_summary(
            nav_df=pd.DataFrame(),
            sector_index_df=pd.DataFrame(),
            market_index_df=pd.DataFrame(),
        )
        self.assertEqual(res["validation_state"], "数据不足")

    def test_holding_concentration_metrics(self) -> None:
        top_holdings = [
            {"code": "000001", "weight_pct": 30.0},
            {"code": "000002", "weight_pct": 25.0},
            {"code": "000003", "weight_pct": 10.0},
        ]
        out = holding_concentration_metrics(top_holdings)
        self.assertIn("top10_weight_pct", out)
        self.assertIn("hhi_pct", out)

    def test_industry_concentration_hhi(self) -> None:
        industry_weights = [{"industry": "A", "weight_pct": 60.0}, {"industry": "B", "weight_pct": 40.0}]
        out = industry_concentration_hhi(industry_weights)
        self.assertIn("industry_hhi_pct", out)


if __name__ == "__main__":
    unittest.main()

