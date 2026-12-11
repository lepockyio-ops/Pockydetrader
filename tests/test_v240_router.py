"""v2.40：策略路由（FwRouter + fw_router）。

用户设定（2026-12-11）：震荡一套策略、趋势一套策略；第一版只在趋势槽位挂 MartinLukPullback，震荡槽位空置。
只挂一个子策略时，信号必须与单独运行这个子策略逐行相同（入场计划多一个 k=）。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
import framework_base as F  # noqa: E402
import fw_ops as O  # noqa: E402
import fw_regime as RG  # noqa: E402
import fw_router as R  # noqa: E402
import MartinLukPullback as M  # noqa: E402
from FwRouter import FwRouter  # noqa: E402

PAIR = "ETH/USDT:USDT"
SLOTS = {"up": "trend", "down": "trend", "range": None}


def hourly(n=24 * 120, seed=3):
    rng = np.random.default_rng(seed)
    drift = np.repeat(rng.choice([-0.004, 0.0, 0.004], n // 240 + 1), 240)[:n] / 10
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.006, n) + drift))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.001, n))
    hi = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.003, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.003, n)))
    return pd.DataFrame({"date": pd.date_range("2025-01-01", periods=n, freq="1h", tz="UTC"), "open": o, "high": hi,
                         "low": lo, "close": c, "volume": 1.0})


def daily_of(h):
    d = h.set_index("date").resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return d.reset_index()


H = hourly()
D = daily_of(H)


def states(n, seed=5):
    rng = np.random.default_rng(seed)
    s = np.repeat(rng.choice([1.0, -1.0, 0.0, np.nan], n // 48 + 1, p=[0.4, 0.3, 0.2, 0.1]), 48)[:n]
    return s


def make(cls, config=None):
    cfg = {"candle_type_def": "futures", **(config or {})}
    s = cls(cfg)
    s.dp = SimpleNamespace(runmode=SimpleNamespace(value="backtest"),
                           get_pair_dataframe=lambda p, tf, *a, **k: D.copy() if tf == "1d" else H.copy(),
                           get_analyzed_dataframe=lambda p, tf: (pd.DataFrame(), None), current_whitelist=lambda: [PAIR],
                           market=lambda p: {"symbol": p, "base": "ETH", "quote": "USDT", "settle": "USDT"})
    st = states(len(H))
    s._add_regime_columns = lambda d, m: d.assign(regime=st[:len(d)], regime_asset=np.nan)
    return s


def run(s):
    md = {"pair": PAIR}
    return s.advise_entry(s.advise_indicators(H.copy(), md), md)


def strip_route(tags):
    return [t.replace("|k=MartinLukPullback", "") if isinstance(t, str) else t for t in tags]


# ------------------------------------------------------------------ 配置
def test_settings_defaults_and_validation():
    assert R.settings({}) == {"trend": "MartinLukPullback", "range": None}
    assert R.settings({"fw_router": {"trend": "MartinLukML05"}}) == {"trend": "MartinLukML05"}
    for bad in ({}, {"trend": None}, {"tr|end": "X"}, {"trend": "not a class"}, {"trend": "FwRouter"}, [1], {"a__b": "X"}):
        with pytest.raises(ValueError):
            R.settings({"fw_router": bad})


def test_load_class_checks():
    assert R.load_class("MartinLukPullback") is M.MartinLukPullback
    with pytest.raises(ValueError):
        R.load_class("NoSuchStrategy")
    with pytest.raises(ValueError):
        R.load_class("FwRouter")


def test_sub_must_declare_the_slot_and_timeframe():
    with pytest.raises(ValueError, match="槽位"):
        FwRouter({"candle_type_def": "futures", "fw_router": {"range": "MartinLukPullback"}})
    s = make(FwRouter, {"fw_router": {"trend": "MartinLukML05"}, "fw_regime": {"slots": SLOTS}})
    with pytest.raises(ValueError, match="周期"):
        s.validate_settings()


def test_router_takes_risk_params_and_files_from_primary():
    s = make(FwRouter)
    assert s.regime_slots() == {"trend"}
    assert s.framework_params == M.MartinLukPullback.framework_params
    assert s.risk_scaling == M.MartinLukPullback.risk_scaling
    assert s.startup_candle_count >= M.MartinLukPullback.startup_candle_count
    assert set(s.regime_params) == set(M.MartinLukPullback.regime_params)
    assert any(f.endswith("MartinLukPullback.py") for f in s.strategy_files())
    snap = O.version_snapshot(s.strategy_files(), s.fw, s.config)
    assert "strategy:MartinLukPullback.py" in snap["code"] and "strategy:FwRouter.py" in snap["code"]


# ------------------------------------------------------------------ 只挂 Pullback：信号与单独运行逐行相同
@pytest.mark.parametrize("config", [{}, {"fw_regime": {"slots": SLOTS}}, {"fw_regime": {"slots": SLOTS, "unknown": "allow"}},
                                    {"fw_regime": {"slots": SLOTS, "params": {"enabled": True,
                                                                             "down": {"strategy": {"support_period": 30}}}}}])
def test_single_sub_matches_standalone(config):
    a = run(make(M.MartinLukPullback, config))
    b = run(make(FwRouter, config))
    n = int(a["enter_long"].sum() + a["enter_short"].sum())
    assert n > 0
    for c in ("enter_long", "enter_short"):
        assert a[c].tolist() == b[c].tolist()
    m = (a["enter_long"] == 1) | (a["enter_short"] == 1)
    assert strip_route(b["enter_tag"][m]) == a["enter_tag"][m].tolist()
    assert all(F.decode_plan(t)["route"] == "MartinLukPullback" for t in b["enter_tag"][m])


def test_range_slot_left_empty_blocks_entries():
    b = run(make(FwRouter, {"fw_regime": {"slots": SLOTS}}))
    st = states(len(H))
    on = (b["enter_long"] == 1) | (b["enter_short"] == 1)
    assert on.any() and not on[(st == 0.0)].any() and not on[np.isnan(st)].any()


def test_route_rows():
    s = make(FwRouter, {"fw_regime": {"slots": SLOTS}})
    df = pd.DataFrame({"regime": [1.0, -1.0, 0.0, np.nan]})
    assert s.route_rows(df).tolist() == ["trend", "trend", None, "trend"]   # 未知：只有一个子策略时交给它，由 unknown 决定
    s2 = make(FwRouter)
    assert s2.route_rows(df).tolist() == ["trend"] * 4                      # 没有设 slots：全部交给唯一的子策略


def test_multiple_subs_need_slots(monkeypatch):
    s = make(FwRouter)
    other = M.MartinLukPullback({"candle_type_def": "futures"})
    monkeypatch.setattr(s, "router_subs", lambda: {"trend": s._router_subs["trend"], "range": other})
    with pytest.raises(ValueError, match="slots"):
        s.validate_settings()
    df = pd.DataFrame({"regime": [np.nan]})
    s.config["fw_regime"] = {"slots": {"up": "trend", "down": "trend", "range": "range"}}
    assert s.route_rows(df).tolist() == [None]                              # 多个子策略时状态未知不开仓


# ------------------------------------------------------------------ 离场交回开仓的子策略
class Tr:
    def __init__(self, tag, open_rate=100.0, stop=98.0, short=False):
        self.id, self.pair = 1, PAIR
        self.enter_tag, self.open_rate, self.is_short, self.amount = tag, open_rate, short, 100.0
        self.cd = {"stop_px": stop, "init_amount": 100.0}

    def get_custom_data(self, k):
        return self.cd.get(k)

    def set_custom_data(self, k, v):
        self.cd[k] = v


def test_exit_goes_to_opening_sub():
    s = make(FwRouter, {"fw_regime": {"slots": SLOTS}})
    tag = F.encode_plan(98.0, None, "2025-01-01", "luk_pullback_proxy_v1", regime="u", route="MartinLukPullback")
    t = Tr(tag)
    assert s.strategy_exit(PAIR, t, None, 105.9, None) is None
    assert s.strategy_exit(PAIR, t, None, 106.0, None) == "luk_3R_long"     # Pullback 的 3R 目标
    assert s.take_profit_legs(t) == []
    old = Tr("fw|s=98|c=|t=1700000000|u=luk_pullback_proxy_v1")           # v2.40 以前开的仓：交给唯一的子策略
    assert s.strategy_exit(PAIR, old, None, 106.0, None) == "luk_3R_long"


def test_exit_signal_only_for_own_trades():
    s = make(FwRouter)
    row = pd.Series({"close": 100.0, R.col("trend", "exit_long"): 1, R.col("trend", "exit_short"): 0})
    t = Tr(F.encode_plan(98.0, None, "2025-01-01", "x", route="MartinLukPullback"))
    assert s.strategy_exit(PAIR, t, None, 100.0, row) == "MartinLukPullback_exit_signal"
    ts = Tr(F.encode_plan(102.0, None, "2025-01-01", "x", route="MartinLukPullback"), stop=102.0, short=True)
    assert s.strategy_exit(PAIR, ts, None, 100.0, row) is None


def test_unmounted_route_left_to_framework(monkeypatch):
    s = make(FwRouter)
    other = M.MartinLukPullback({"candle_type_def": "futures"})
    monkeypatch.setattr(s, "router_subs", lambda: {"trend": s._router_subs["trend"], "range": other})
    t = Tr(F.encode_plan(98.0, None, "2025-01-01", "x", route="GoneStrategy"))
    assert s.trade_slot(t) is None and s.strategy_exit(PAIR, t, None, 200.0, None) is None and s.take_profit_legs(t) == []


# ------------------------------------------------------------------ 入场计划 k=
def test_plan_route_field():
    t = F.encode_plan(98, None, "2025-01-01", "u=k=x", regime="u", asset="l", route="Some|Name=")
    p = F.decode_plan(t)
    assert p["route"] == "SomeName" and p["user"] == "u=k=x"
    assert F.decode_plan(F.encode_plan(98, None, "2025-01-01", "x"))["route"] is None


def test_delay1_moves_route_with_signal(monkeypatch):
    monkeypatch.setenv("S03_RESEARCH_OVERRIDES", '{"research_entry_delay_bars": 1}')

    class Bare(F.FrameworkStrategy):
        timeframe = "1h"

        def populate_indicators(self, df, md):
            return df

        def populate_entry_trend(self, df, md):
            df["fw_route"] = ["A", None, None]
            return df

        def populate_exit_trend(self, df, md):
            return df

    s = Bare.__new__(Bare)
    s.config = {}
    s.dp = SimpleNamespace(runmode=SimpleNamespace(value="backtest"), get_pair_dataframe=lambda p, tf: pd.DataFrame())
    s._add_regime_columns = lambda d, m: d.assign(regime=1.0)
    df = pd.DataFrame({"date": pd.date_range("2025-03-01", periods=3, freq="1h", tz="UTC"), "close": 100.0,
                       "enter_long": [1, 0, 0], "enter_short": 0, "fw_stop": 99.0})
    out = s.advise_entry(df, {"pair": PAIR})
    assert out["enter_long"].tolist() == [0, 1, 0] and F.decode_plan(out["enter_tag"][1])["route"] == "A"


def test_bot_start_slot_check_uses_router_slots():
    s = make(FwRouter, {"fw_regime": {"slots": {"up": "other", "down": "other", "range": None}}})
    assert not (s.regime_slots() & set(RG.settings(s.config)["slots"].values()))


def test_sub_frame_and_row_strip_prefix():
    s = make(FwRouter)
    df = pd.DataFrame({"close": [1.0], "regime": [1.0], R.col("trend", "ema9_1d"): [2.0], R.col("range", "x"): [3.0]})
    sf = s.sub_frame(df, "trend")
    assert list(sf.columns) == ["close", "regime", "ema9_1d"]
    row = s.sub_row(df.iloc[0], "trend")
    assert row["ema9_1d"] == 2.0 and "x" not in row and s.sub_row(None, "trend") is None
