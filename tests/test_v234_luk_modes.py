"""v2.34：MartinLukPullback 的可选退出模式（luk_exit V0–V3）与日线回撤入场背景（luk_entry daily_pullback）。

默认（V0 + proxy）必须与改动前逐行一致；可选模式只在配置里打开。阈值都是示例值，测试只验证逻辑，不代表收益。
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
import MartinLukPullback as M  # noqa: E402

NOW = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)


class Tr:
    def __init__(self, open_rate, amount=100.0, init=100.0, short=False, stop=None):
        self.open_rate, self.amount, self.is_short = open_rate, amount, short
        self.cd = {"init_amount": init}
        if stop is not None:
            self.cd["stop_px"] = stop

    def get_custom_data(self, k):
        return self.cd.get(k)

    def set_custom_data(self, k, v):
        self.cd[k] = v


def strat(config=None):
    s = M.MartinLukPullback.__new__(M.MartinLukPullback)
    s.config = dict(config or {})
    return s


def row(close_d, ema9, ema21, day_open, fast_up=0, fast_down=0):
    return pd.Series({"close_1d": close_d, "ema9_1d": ema9, "ema21_1d": ema21, "date_1d": pd.Timestamp(day_open),
                      "fast_up_1d": fast_up, "fast_down_1d": fast_down})


# ------------------------------------------------------------------ 配置校验
def test_settings_defaults_and_validation():
    assert M.exit_settings(None)["mode"] == "V0" and M.entry_settings({})["mode"] == "proxy"
    assert M.exit_settings({"luk_exit": {"mode": "V3"}})["mode"] == "V3"
    for bad in ({"luk_exit": {"mode": "V9"}}, {"luk_exit": {"mode": "V1", "x": 1}}, {"luk_exit": "V1"},
                {"luk_entry": {"mode": "breakout"}}):
        with pytest.raises(ValueError):
            M.exit_settings(bad) if "luk_exit" in bad else M.entry_settings(bad)


# ------------------------------------------------------------------ 退出模式
def test_take_profit_legs_by_mode():
    assert strat().take_profit_legs(Tr(100)) == []
    for m in ("V1", "V2", "V3"):
        assert strat({"luk_exit": {"mode": m}}).take_profit_legs(Tr(100)) == [(3.0, 0.15, "luk_trim_3R")]


def test_v0_keeps_3r_exit():
    s = strat()
    t = Tr(100.0, stop=98.0)
    assert s.strategy_exit("X", t, NOW, 105.9, None) is None
    assert s.strategy_exit("X", t, NOW, 106.0, None) == "luk_3R_long"
    ts = Tr(100.0, short=True, stop=102.0)
    assert s.strategy_exit("X", ts, NOW, 94.0, None) == "luk_3R_short"


def test_trail_modes_ignore_3r_and_wait_for_trim():
    s = strat({"luk_exit": {"mode": "V1"}})
    t = Tr(100.0, stop=98.0)                                     # 未卖出：哪怕到 10R、日线已跌破均线也不离场
    assert s.strategy_exit("X", t, NOW, 120.0, row(90, 95, 93, NOW)) is None
    assert t.cd["luk_trail_ema"] == "ema9"


def test_breakeven_after_trim():
    s = strat({"luk_exit": {"mode": "V2"}})
    t = Tr(100.0, amount=85.0, stop=98.0)
    assert s.strategy_exit("X", t, NOW, 100.5, row(110, 105, 104, NOW - timedelta(days=3))) is None
    assert s.strategy_exit("X", t, NOW + timedelta(hours=1), 100.0, None) == "luk_be_long"
    ts = Tr(100.0, amount=85.0, short=True, stop=102.0)
    assert s.strategy_exit("X", ts, NOW, 100.0, None) == "luk_be_short"


def test_trail_only_counts_daily_closes_after_trim():
    s = strat({"luk_exit": {"mode": "V1"}})
    t = Tr(100.0, amount=85.0, stop=98.0)
    old_day = pd.Timestamp("2026-10-28", tz="UTC")               # 收盘于 10-29 00:00，早于卖出（10-29 12:00）
    assert s.strategy_exit("X", t, NOW, 110.0, row(108, 109, 105, old_day)) is None
    assert t.cd["luk_trim_at"] == NOW.isoformat()
    new_day = pd.Timestamp("2026-10-29", tz="UTC")               # 收盘于 10-30 00:00，晚于卖出
    later = NOW + timedelta(hours=13)
    assert s.strategy_exit("X", t, later, 110.0, row(110, 109, 105, new_day)) is None      # 收盘仍在 EMA9 上
    assert s.strategy_exit("X", t, later, 110.0, row(108, 109, 105, new_day)) == "luk_trail_ema9_long"


def test_v2_uses_ema21_and_short_mirror():
    day = pd.Timestamp("2026-10-30", tz="UTC")
    s = strat({"luk_exit": {"mode": "V2"}})
    t = Tr(100.0, amount=85.0, stop=98.0)
    assert s.strategy_exit("X", t, NOW, 110.0, row(108, 109, 105, day)) is None            # 只破 EMA9 不算
    assert s.strategy_exit("X", t, NOW, 110.0, row(104, 109, 105, day)) == "luk_trail_ema21_long"
    ts = Tr(100.0, amount=85.0, short=True, stop=102.0)
    assert s.strategy_exit("X", ts, NOW, 90.0, row(96, 92, 95, day)) == "luk_trail_ema21_short"


def test_v3_fixes_line_on_first_check():
    day = pd.Timestamp("2026-10-30", tz="UTC")
    s = strat({"luk_exit": {"mode": "V3"}})
    fast = Tr(100.0, stop=98.0)
    s.strategy_exit("X", fast, NOW, 101.0, row(101, 100, 99, day, fast_up=1))
    assert fast.cd["luk_trail_ema"] == "ema9"
    s.strategy_exit("X", fast, NOW, 101.0, row(101, 100, 99, day, fast_up=0))              # 之后不再改变
    assert fast.cd["luk_trail_ema"] == "ema9"
    slow = Tr(100.0, stop=98.0)
    s.strategy_exit("X", slow, NOW, 101.0, row(101, 100, 99, day, fast_up=0))
    assert slow.cd["luk_trail_ema"] == "ema21"
    short_fast = Tr(100.0, short=True, stop=102.0)
    s.strategy_exit("X", short_fast, NOW, 99.0, row(99, 100, 101, day, fast_down=1))
    assert short_fast.cd["luk_trail_ema"] == "ema9"


def test_trail_missing_daily_data_holds():
    s = strat({"luk_exit": {"mode": "V1"}})
    t = Tr(100.0, amount=85.0, stop=98.0)
    assert s.strategy_exit("X", t, NOW, 110.0, row(np.nan, 109, 105, NOW)) is None


# ------------------------------------------------------------------ 日线回撤背景
def daily_frame(closes, lows=None, highs=None):
    n = len(closes)
    dates = pd.date_range("2026-01-01", periods=n, freq="D", tz="UTC")
    c = pd.Series(closes, dtype=float)
    return pd.DataFrame({"date": dates, "open": c, "high": highs if highs is not None else c * 1.01,
                         "low": lows if lows is not None else c * 0.99, "close": c, "volume": 1.0})


def uptrend_then_pullback(pull_days=4):
    up = list(np.geomspace(100, 300, 80))                        # 稳步上涨（20 天约 +32%），EMA 多头排列
    peak = up[-1]
    pb = [peak * (1 - 0.015 * (i + 1)) for i in range(pull_days)]
    return up + pb


def test_pb_long_positive_and_window():
    d = M.daily_columns(daily_frame(uptrend_then_pullback(4)))
    last = d.iloc[-1]
    assert last["low"] <= last["ema9"] * 1.005 and last["close"] >= last["ema21"] * 0.99
    assert int(last["pb_long"]) == 1 and int(last["pb_short"]) == 0
    d2 = M.daily_columns(daily_frame(uptrend_then_pullback(2)))   # 只回撤 2 天：不足 3 天
    assert int(d2.iloc[-1]["pb_long"]) == 0
    d9 = M.daily_columns(daily_frame(uptrend_then_pullback(9)))   # 9 天：超过 7 天
    assert int(d9.iloc[-1]["pb_long"]) == 0


def test_pb_long_negative_without_prior_run():
    flat = [100.0 + (i % 3) * 0.1 for i in range(90)]
    assert int(M.daily_columns(daily_frame(flat)).iloc[-1]["pb_long"]) == 0


def test_pb_short_mirror():
    down = list(np.geomspace(300, 100, 80))
    trough = down[-1]
    bounce = [trough * (1 + 0.015 * (i + 1)) for i in range(3)]
    d = M.daily_columns(daily_frame(down + bounce))
    assert int(d.iloc[-1]["pb_short"]) == 1 and int(d.iloc[-1]["pb_long"]) == 0


def test_daily_columns_no_lookahead():
    closes = uptrend_then_pullback(4) + [150, 170, 120, 180]
    full = M.daily_columns(daily_frame(closes))
    k = len(closes) - 4
    prefix = M.daily_columns(daily_frame(closes[:k]))
    cols = ["ema9", "ema21", "ema50", "fast_up", "fast_down", "pb_long", "pb_short", "trend_ok", "trend_short"]
    pd.testing.assert_frame_equal(full[cols].iloc[:k].reset_index(drop=True), prefix[cols].reset_index(drop=True))


# ------------------------------------------------------------------ 入场：默认不变，日线模式只换背景
def h1_frame(long_bg: int, pb_long: int):
    """构造一段满足 1h 回踩触发的数据：上一根触及均线，本根收回均线、突破前高、收阳。"""
    n = 30
    close = np.full(n, 100.0)
    close[-2], close[-1] = 99.9, 101.0
    df = pd.DataFrame({"date": pd.date_range("2026-10-01", periods=n, freq="h", tz="UTC"),
                       "open": close - 0.2, "high": close + 0.3, "low": close - 0.5, "close": close, "volume": 1.0})
    df.loc[n - 1, "open"] = 100.0
    df.loc[n - 2, "high"] = 100.2
    df["trend_ok_1d"], df["trend_short_1d"] = long_bg, 0
    df["pb_long_1d"], df["pb_short_1d"] = pb_long, 0
    return df


def run_entry(config, df):
    s = strat({"exchange": {"pair_whitelist": []}, **config})
    df = s.populate_indicators(df, {"pair": "X/USDC:USDC"})
    return s.populate_entry_trend(df, {"pair": "X/USDC:USDC"})


def test_default_entry_uses_trend_filter_and_old_tag():
    out = run_entry({}, h1_frame(long_bg=1, pb_long=0))
    assert out["enter_long"].iloc[-1] == 1 and out["enter_tag"].iloc[-1] == "luk_pullback_proxy_v1"
    assert run_entry({}, h1_frame(long_bg=0, pb_long=1))["enter_long"].iloc[-1] == 0


def test_daily_pullback_entry_swaps_only_background():
    cfg = {"luk_entry": {"mode": "daily_pullback"}}
    out = run_entry(cfg, h1_frame(long_bg=0, pb_long=1))
    assert out["enter_long"].iloc[-1] == 1 and out["enter_tag"].iloc[-1] == "luk_dpb_long"
    base = run_entry({}, h1_frame(long_bg=1, pb_long=0))
    assert out["fw_stop"].iloc[-1] == base["fw_stop"].iloc[-1]                 # 止损与最差入场价不变
    assert out["fw_entry_cap"].iloc[-1] == base["fw_entry_cap"].iloc[-1]
    assert run_entry(cfg, h1_frame(long_bg=1, pb_long=0))["enter_long"].iloc[-1] == 0
