"""v2.39：MartinLukML05（原分支草稿 v2.36）（按 ML05 复现 Martin Luk 的完整流程：选股 → 日线背景 → 下杀到支撑 → 5 分钟触发 → LOD 止损 → 分批 + 9 EMA 跟踪）。

只测规则实现、止损选择、离场与防前视，不代表策略有效。
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))

import fw_selection as L  # noqa: E402
import MartinLukML05 as M  # noqa: E402
from test_v239_fw_selection import D0, DAYS, UNIVERSE  # noqa: E402

UP, DN = "AAA/USDT:USDT", "EEE/USDT:USDT"
DAY = D0 + pd.Timedelta(days=DAYS)          # 最后一根日线的次日


def strat(cfg: dict | None = None, data: dict | None = None):
    s = M.MartinLukML05.__new__(M.MartinLukML05)
    s.config = {"fw_selection": {"enabled": False}} if cfg is None else cfg
    data = UNIVERSE if data is None else data
    s.dp = SimpleNamespace(get_pair_dataframe=lambda p, tf: data.get(p, pd.DataFrame()).copy(),
                           current_whitelist=lambda: list(data), runmode=SimpleNamespace(value="backtest"))
    L.SelectionMixin._sel_cache.clear()
    return s


def last_daily(pair: str) -> pd.Series:
    return M.ml05_daily(UNIVERSE[pair], M.ml05_settings({})).iloc[-1]


def bars(level: float, long: bool = True, shift: float = 0.0, wick: float | None = None, n: int = 16) -> pd.DataFrame:
    """当天的 5 分钟 K 线：前 10 根朝 level 回落（空单：反弹），第 11 根起反向突破前一根。"""
    sgn = 1 if long else -1
    closes = [level * (1 + sgn * (0.02 - 0.0019 * k) + shift) for k in range(10)]
    for _ in range(n - 10):
        closes.append(closes[-1] * (1 + sgn * 0.004))
    opens = [closes[0] * (1 + sgn * 0.001)] + closes[:-1]
    hi = [max(a, b) * 1.0005 for a, b in zip(opens, closes)]
    lo = [min(a, b) * 0.9995 for a, b in zip(opens, closes)]
    if wick is not None:
        if long:
            lo[3] = level * (1 - wick)
        else:
            hi[3] = level * (1 + wick)
    return pd.DataFrame({"date": pd.date_range(DAY, periods=n, freq="5min"), "open": opens, "high": hi, "low": lo,
                         "close": closes, "volume": np.full(n, 10.0)})


def run(s, df, pair):
    """策略信号 + 框架的选股过滤（v2.39 起由 advise_entry 调用 _apply_selection）。"""
    ind = s.populate_indicators(df, {"pair": pair})
    return s._apply_selection(s.populate_entry_trend(ind, {"pair": pair}), pair)


# ------------------------------------------------------------------ 配置与日线
def test_settings_validation():
    assert M.ml05_settings({})["trims"] == [[3.0, 0.15], [5.0, 0.15]]
    for bad in ({"x": 1}, {"trims": [[3, 0.6], [5, 0.5]]}, {"trims": "3R"}, {"touch_tol": -1},
                {"avwap_lookback": 1.5}, {"breakeven_after_trim": 1}):
        with pytest.raises(ValueError):
            M.ml05_settings({"luk_ml05": bad})


def test_selection_on_by_default_and_can_be_disabled():
    assert strat({}).selection_settings()["enabled"] is True
    assert strat().selection_settings()["enabled"] is False


def test_anchored_vwap_from_swing_high():
    d = pd.DataFrame({"high": [10, 12, 11, 11], "low": [9, 11, 10, 10], "close": [9.5, 11.5, 10.5, 10.5],
                      "volume": [1, 1, 3, 1]})
    av = M.anchored_vwap(d, 3, "high")
    tp = (d["high"] + d["low"] + d["close"]) / 3
    assert np.isnan(av.iloc[1])
    assert av.iloc[2] == pytest.approx((tp[1] * 1 + tp[2] * 3) / 4)        # 锚点 = 近 3 天最高价那天（第 2 天）
    assert av.iloc[3] == pytest.approx((tp[1] + tp[2] * 3 + tp[3]) / 5)


def test_daily_context_up_and_down():
    assert last_daily(UP)["d_up"] == 1 and last_daily(UP)["d_down"] == 0
    assert last_daily(DN)["d_down"] == 1


# ------------------------------------------------------------------ 入场
def test_long_flush_to_ema9_then_5m_breakout_uses_lod_stop():
    e9 = last_daily(UP)["d_ema9"]
    out = run(strat(), bars(e9), UP)
    hits = out.index[out["enter_long"] == 1]
    assert len(hits) and hits[0] == 10                                       # 第一根反向突破前一根高点的 K 线
    row = out.loc[10]
    assert row["fw_stop"] == pytest.approx(out.loc[:10, "low"].min() * 0.999)   # 当天最低价
    assert row["enter_tag"] == "ml05_pullback_long" and out.loc[:9, "enter_long"].eq(0).all()


def test_no_entry_without_touching_support():
    e9 = last_daily(UP)["d_ema9"]
    assert run(strat(), bars(e9, shift=0.04), UP)["enter_long"].eq(0).all()


def test_wide_lod_falls_back_to_bar_low():
    e9 = last_daily(UP)["d_ema9"]
    out = run(strat(), bars(e9, wick=0.015), UP)                             # 当天最低价离入场 > 0.5 × ADR
    row = out.loc[10]
    assert row["enter_long"] == 1
    assert row["fw_stop"] == pytest.approx(min(out.loc[10, "low"], out.loc[9, "low"]) * 0.999)


def test_short_mirror():
    e9 = last_daily(DN)["d_ema9"]
    out = run(strat(), bars(e9, long=False), DN)
    assert out.loc[10, "enter_short"] == 1 and out.loc[:9, "enter_short"].eq(0).all()
    assert out.loc[10, "fw_stop"] == pytest.approx(out.loc[:10, "high"].max() * 1.001)
    assert run(strat(), bars(last_daily(UP)["d_ema9"], long=False), UP)["enter_short"].eq(0).all()   # 上行日线不做空


def test_daily_context_only_from_previous_close():
    """当天的小时线 / 5 分钟线只能看到上一根日线；今天的日线（还没收盘）改成什么都不影响信号。"""
    e9 = last_daily(UP)["d_ema9"]
    data = {p: d.copy() for p, d in UNIVERSE.items()}
    today = data[UP].iloc[[-1]].copy()
    today["date"] = DAY
    today[["open", "high", "low", "close"]] = 1.0                               # 今天暴跌（未来数据）
    data[UP] = pd.concat([data[UP], today], ignore_index=True)
    a = run(strat(), bars(e9), UP)
    b = run(strat(data=data), bars(e9), UP)
    pd.testing.assert_series_equal(a["enter_long"], b["enter_long"])
    pd.testing.assert_series_equal(a["d_ema9_1d"], b["d_ema9_1d"])


def test_selection_applies_by_default():
    e9 = last_daily(UP)["d_ema9"]
    cfg = {"fw_selection": {"potent": {"top_pct": 20}}}                       # 测试只有 6 个币
    assert run(strat(cfg), bars(e9), UP)["enter_long"].sum() > 0                 # AAA 通过全部选股规则
    e9b = M.ml05_daily(UNIVERSE["BBB/USDT:USDT"], M.ml05_settings({})).iloc[-1]["d_ema9"]
    assert run(strat(cfg), bars(e9b), "BBB/USDT:USDT")["enter_long"].eq(0).all()   # 没有强势日 → 被选股过滤
    assert run(strat(), bars(e9b), "BBB/USDT:USDT")["enter_long"].sum() > 0        # 关掉选股就有信号


# ------------------------------------------------------------------ 离场
class Tr(SimpleNamespace):
    def get_custom_data(self, k):
        return self.cd.get(k)

    def set_custom_data(self, k, v):
        self.cd[k] = v


def trade(short=False, amount=1.0, max_rate=None, min_rate=None, days=0.5):
    now = DAY + pd.Timedelta(days=days)
    return Tr(is_short=short, open_rate=100.0, amount=amount, open_date_utc=DAY.to_pydatetime(),
              max_rate=max_rate, min_rate=min_rate, cd={"stop_px": 102.0 if short else 98.0, "init_amount": 1.0}), now


ROW = pd.Series({"d_ema9_1d": 101.0, "d_adr_1d": 0.04})


def test_take_profit_legs():
    s = strat()
    assert s.take_profit_legs(None) == [(3.0, 0.15, "ml05_trim_3R"), (5.0, 0.15, "ml05_trim_5R")]


def test_breakeven_after_first_trim():
    s = strat()
    t, now = trade(amount=0.85, max_rate=107)
    assert s.strategy_exit(UP, t, now, 100.0, ROW) == "ml05_be_long"
    t, now = trade(amount=1.0, max_rate=101)
    assert s.strategy_exit(UP, t, now, 99.5, ROW) is None                         # 没卖过：只有原始止损（框架负责）


def test_trail_below_ema9_only_after_1r():
    s = strat()
    s.dp.runmode = SimpleNamespace(value="dry_run")          # v2.51：实盘口径；回测去掉前视的口径见 test_v251_audit7
    t, now = trade(max_rate=101.5)                                                # 没到 +1R（R = 2）
    assert s.strategy_exit(UP, t, now, 99.5, ROW) is None
    t, now = trade(max_rate=103)
    assert s.strategy_exit(UP, t, now, 101.0 * (1 - 0.01) + 0.01, ROW) is None    # EMA9 − 0.25 × ADR 以上
    assert s.strategy_exit(UP, t, now, 101.0 * (1 - 0.01) - 0.01, ROW) == "ml05_trail_ema9_long"


def test_short_time_exit_and_trail():
    s = strat()
    s.dp.runmode = SimpleNamespace(value="dry_run")          # v2.51：实盘口径
    t, now = trade(short=True, min_rate=99, days=3.1)
    assert s.strategy_exit(DN, t, now, 99.0, ROW) == "ml05_short_time"
    t, now = trade(short=True, min_rate=97, days=1)
    row = pd.Series({"d_ema9_1d": 99.0, "d_adr_1d": 0.04})
    assert s.strategy_exit(DN, t, now, 99.0 * 1.01 + 0.01, row) == "ml05_trail_ema9_short"


def test_freqtrade_millisecond_timestamps_ml05():
    """回归：走 freqtrade 的 ohlcv_to_dataframe（pandas 3 下 date 为毫秒单位），ML05 不能崩，且结果和纳秒数据一致。"""
    from test_v239_fw_selection import ft_frame
    ms_data = {p: ft_frame(d, "1d") for p, d in UNIVERSE.items()}
    e9 = last_daily(UP)["d_ema9"]
    df = bars(e9)
    df_ms = ft_frame(df, "5m")
    assert str(df_ms["date"].dtype).startswith("datetime64[ms")
    cfg = {"fw_selection": {"enabled": True, "potent": {"top_pct": 20}}}
    ref = run(strat(cfg), df, UP)
    got = run(strat(cfg, ms_data), df_ms, UP)
    for col in ("enter_long", "enter_short", "fw_stop", "d_ema9"):
        if col in ref:
            pd.testing.assert_series_equal(got[col].reset_index(drop=True), ref[col].reset_index(drop=True),
                                           check_dtype=False, check_names=False)
