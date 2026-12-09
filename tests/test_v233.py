"""v2.33：MartinLukPullback 的方向过滤（BTC 日线 200 日均线，默认关闭，配置 luk_regime 打开）。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
import MartinLukPullback as M  # noqa: E402

PAIR = "ETH/USDC:USDC"
BTC = "BTC/USDC:USDC"


def btc_daily(closes, start="2026-01-01"):
    d = pd.DataFrame({"date": pd.date_range(start, periods=len(closes), freq="1D", tz="UTC"),
                      "close": np.asarray(closes, dtype=float)})
    d["open"] = d["high"] = d["low"] = d["close"]
    d["volume"] = 1.0
    return d


def signals(dates, long_at=(), short_at=()):
    df = pd.DataFrame({"date": dates})
    df["enter_long"], df["enter_short"], df["enter_tag"] = 0, 0, ""
    df["fw_stop"], df["fw_entry_cap"] = float("nan"), float("nan")
    for i in long_at:
        df.loc[i, ["enter_long", "enter_tag", "fw_stop", "fw_entry_cap"]] = (1, "luk_pullback_proxy_v1", 90.0, 100.1)
    for i in short_at:
        df.loc[i, ["enter_short", "enter_tag", "fw_stop", "fw_entry_cap"]] = (1, "luk_short_proxy_v2", 110.0, 99.9)
    return df


def strat(config=None, daily=None, classes=None):
    s = M.MartinLukPullback.__new__(M.MartinLukPullback)
    s.config = dict(config or {})
    data = {BTC: daily if daily is not None else pd.DataFrame()}
    s.dp = SimpleNamespace(get_pair_dataframe=lambda p, tf: data.get(p, pd.DataFrame()),
                           runmode=SimpleNamespace(value="backtest"))
    s.asset_class = lambda p: (classes or {}).get(p)
    return s


ON = {"luk_regime": {"enabled": True, "sma_days": 3}}


def test_settings_default_off_and_validation():
    st = M.regime_settings({})
    assert st["enabled"] is False and st["sma_days"] == 200 and st["band_pct"] == 0.0 and st["classes"] is None
    assert M.regime_settings({"luk_regime": {"enabled": True}})["enabled"] is True
    for bad in ({"enabled": "yes"}, {"sma_days": 1}, {"sma_days": 200.0}, {"band_pct": -1},
                {"classes": "crypto"}, {"bogus": 1}):
        with pytest.raises(ValueError):
            M.regime_settings({"luk_regime": bad})
    with pytest.raises(ValueError):
        M.regime_settings({"luk_regime": [True]})


def test_regime_columns_above_below_and_unknown():
    r = M.regime_columns(btc_daily([10, 10, 10, 13, 7, 10]), 3, 0.0)
    # 前两天均线不足 → 未知；第 3、6 天收盘等于均线 → 两边都不允许
    assert r["regime_long"].isna().tolist()[:2] == [True, True]
    assert r["regime_long"].tolist()[2:] == [0, 1, 0, 0] and r["regime_short"].tolist()[2:] == [0, 0, 1, 0]
    # 中性带 5%：第 6 天收盘 10 vs 均线 10 → 两边都不允许；第 4 天 13 vs 11 → 仍允许做多
    rb = M.regime_columns(btc_daily([10, 10, 10, 13, 7, 10]), 3, 5.0)
    assert rb["regime_long"].tolist()[3] == 1 and rb["regime_long"].tolist()[5] == 0 and rb["regime_short"].tolist()[5] == 0


def test_disabled_keeps_signals_unchanged():
    dates = pd.date_range("2026-01-10", periods=48, freq="1h", tz="UTC")
    df = signals(dates, long_at=[5], short_at=[30])
    out = strat({}, btc_daily([100] * 20))._apply_regime(df.copy(), PAIR)
    assert out["enter_long"].sum() == 1 and out["enter_short"].sum() == 1


def test_bull_keeps_longs_bear_keeps_shorts():
    daily = btc_daily([100, 100, 100, 110, 120, 80, 70])       # 1/4、1/5 收盘在均线上方；1/6、1/7 在下方
    dates = pd.date_range("2026-01-05 00:00", "2026-01-07 23:00", freq="1h", tz="UTC")
    df = signals(dates, long_at=[2, 30], short_at=[10, 40])     # 1/5 02:00、1/6 06:00 多；1/5 10:00、1/6 16:00 空
    out = strat(ON, daily)._apply_regime(df.copy(), PAIR)
    # 1/5 全天用的是 1/4 收盘后的状态（多头）；1/6 用 1/5 收盘后的状态（多头：120 > 均线 110）
    assert out.loc[2, "enter_long"] == 1 and out.loc[30, "enter_long"] == 1
    assert out.loc[10, "enter_short"] == 0 and out.loc[40, "enter_short"] == 0
    assert out.loc[10, "enter_tag"] == "" and np.isnan(out.loc[10, "fw_stop"])
    # 1/7 全天用 1/6 收盘后的状态（80 < 均线 103.3）：只允许做空
    df2 = signals(dates, long_at=[50], short_at=[60])
    out2 = strat(ON, daily)._apply_regime(df2.copy(), PAIR)
    assert out2.loc[50, "enter_long"] == 0 and out2.loc[60, "enter_short"] == 1


def test_no_lookahead_daily_state_only_after_daily_close():
    """1/6 当天收盘跌破均线：1/6 23:00 这根 1 小时 K 线（收盘时间 = 1/6 日线收盘）开始才算空头，之前仍是多头。"""
    daily = btc_daily([100, 100, 100, 110, 120, 80])
    dates = pd.date_range("2026-01-06 00:00", "2026-01-07 05:00", freq="1h", tz="UTC")
    df = signals(dates)
    out = strat(ON, daily)._apply_regime(df.copy(), PAIR)
    by = out.set_index("date")
    assert by.loc[pd.Timestamp("2026-01-06 22:00", tz="UTC"), "regime_long"] == 1
    assert by.loc[pd.Timestamp("2026-01-06 23:00", tz="UTC"), "regime_long"] == 0
    assert by.loc[pd.Timestamp("2026-01-06 23:00", tz="UTC"), "regime_short"] == 1


def test_unknown_regime_blocks_both_sides():
    dates = pd.date_range("2026-01-02", periods=24, freq="1h", tz="UTC")
    df = signals(dates, long_at=[3], short_at=[9])
    out = strat({"luk_regime": {"enabled": True}}, btc_daily([100] * 10))._apply_regime(df.copy(), PAIR)   # 200 日不够
    assert out["enter_long"].sum() == 0 and out["enter_short"].sum() == 0
    out = strat(ON, None)._apply_regime(df.copy(), PAIR)                                                 # 没有 BTC 日线
    assert out["enter_long"].sum() == 0 and out["enter_short"].sum() == 0


def test_classes_limits_where_filter_applies():
    daily = btc_daily([100, 100, 100, 50, 50, 50, 50])          # 空头状态
    dates = pd.date_range("2026-01-05", periods=24, freq="1h", tz="UTC")
    cfg = {"luk_regime": {"enabled": True, "sma_days": 3, "classes": ["crypto"]}}
    stock = "XYZ-AAPL/USDC:USDC"
    s = strat(cfg, daily, classes={stock: "us_equity"})
    assert s._apply_regime(signals(dates, long_at=[4]), stock)["enter_long"].sum() == 1     # 美股不受过滤
    assert s._apply_regime(signals(dates, long_at=[4]), PAIR)["enter_long"].sum() == 0      # 加密货币受过滤


def test_populate_entry_trend_applies_filter_end_to_end():
    """完整走一遍 populate_entry_trend：日线多头趋势下的做多回踩信号，在 BTC 空头状态下被去掉。"""
    n = 30
    dates = pd.date_range("2026-01-05", periods=n, freq="1h", tz="UTC")
    close = np.full(n, 100.0)
    df = pd.DataFrame({"date": dates, "open": close, "high": close + 0.5, "low": close - 0.5, "close": close,
                       "volume": 1.0, "trend_ok_1d": 1, "trend_short_1d": 0})
    df.loc[24, ["open", "high", "low", "close"]] = (99.0, 99.2, 98.0, 99.0)       # 回踩到均线下方
    df.loc[25, ["open", "high", "low", "close"]] = (99.0, 101.5, 98.9, 101.4)     # 收回均线上方、创新高、收阳
    s = strat({}, btc_daily([100, 100, 100, 50, 50, 50, 50]))
    s.support_period, s.stop_period = M.MartinLukPullback.support_period, M.MartinLukPullback.stop_period
    md = {"pair": PAIR}
    base = s.populate_entry_trend(s.populate_indicators(df, md), md)
    assert base.loc[25, "enter_long"] == 1                                         # 关闭时有信号
    s.config = ON
    filt = s.populate_entry_trend(s.populate_indicators(df, md), md)
    assert filt["enter_long"].sum() == 0 and filt.loc[25, "enter_tag"] == ""
