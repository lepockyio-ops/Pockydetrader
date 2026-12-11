"""v2.36：策略槽位（fw_regime.slots）与按行情改参数（fw_regime.params），以 MartinLukPullback 为例。

用户设定（2026-12-11）：震荡一套策略、趋势一套策略；上涨和下跌逻辑相同、只改参数；震荡槽位暂时空置；
进入震荡后已有持仓按开仓时的止盈止损走完；risk_scale 只能 ≤ 1；持仓期间不改参数。
默认关闭：关闭时 MartinLukPullback 的信号必须与 v2.35 逐行相同（tests/fixtures/MartinLukPullback_v235.py）。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
import framework_base as F  # noqa: E402
import fw_regime as RG  # noqa: E402
import MartinLukPullback as M  # noqa: E402

_spec = importlib.util.spec_from_file_location("MartinLukPullback_v235", ROOT / "tests" / "fixtures" / "MartinLukPullback_v235.py")
OLD = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(OLD)

PAIR = "ETH/USDT:USDT"
SPEC = M.MartinLukPullback.regime_params


def frame(n=600, seed=7, regime=None):
    """合成 1h 行情 + 日线背景列（trend_ok_1d / trend_short_1d 随机开关），足够产生多空回踩信号。"""
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.006, n)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.001, n))
    hi = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.003, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.003, n)))
    df = pd.DataFrame({"date": pd.date_range("2025-03-01", periods=n, freq="1h", tz="UTC"), "open": o, "high": hi,
                       "low": lo, "close": c, "volume": 1.0})
    blk = np.repeat(rng.integers(0, 3, n // 24 + 1), 24)[:n]
    df["trend_ok_1d"] = (blk == 1).astype(int)
    df["trend_short_1d"] = (blk == 2).astype(int)
    if regime is not None:
        df["regime"] = regime
    return df


def strat(cls=M.MartinLukPullback, config=None):
    s = cls.__new__(cls)
    s.config = dict(config or {})
    s.dp = SimpleNamespace(runmode=SimpleNamespace(value="backtest"), get_pair_dataframe=lambda p, tf: pd.DataFrame())
    return s


def signals(s, df):
    out = s.populate_entry_trend(s.populate_indicators(df, {"pair": PAIR}), {"pair": PAIR})
    return out[["enter_long", "enter_short", "fw_stop", "fw_entry_cap", "enter_tag"]]


def cfg(params=None, **kw):
    return {"fw_regime": {**kw, **({"params": params} if params is not None else {})}}


def mixed_regime(n=600):
    r = np.full(n, float(RG.UP))
    r[200:400] = RG.DOWN
    r[400:500] = RG.RANGE
    r[500:520] = np.nan
    return r


# ------------------------------------------------------------------ 配置
def test_params_settings_validation():
    st = RG.settings({})
    assert st["slots"] is None and st["params"] == {"enabled": False, "unknown": "base",
                                                    "up": {"strategy": {}, "risk_scale": 1.0},
                                                    "down": {"strategy": {}, "risk_scale": 1.0}}
    ok = RG.settings(cfg({"enabled": True, "down": {"strategy": {"target_r": 2.5}, "risk_scale": 0.5}},
                         slots={"up": "trend", "down": "trend"}))
    assert ok["slots"] == {"up": "trend", "down": "trend", "range": None}          # 没写的状态 = 空置
    assert ok["params"]["down"]["risk_scale"] == 0.5
    for bad, msg in [({"range": {"strategy": {"target_r": 2}}}, "range"),
                     ({"down": {"risk_scale": 1.2}}, "risk_scale"), ({"down": {"risk_scale": 0}}, "risk_scale"),
                     ({"enabled": "yes"}, "enabled"), ({"unknown": "block"}, "unknown"), ({"x": 1}, "未知"),
                     ({"up": {"strategy": 3}}, "strategy"), ({"up": {"leverage": 3}}, "只能含")]:
        with pytest.raises(ValueError, match=msg):
            RG.settings(cfg(bad))
    for bad in ({"sideways": "trend"}, {"up": ""}, {"up": 3}):
        with pytest.raises(ValueError, match="slots"):
            RG.settings(cfg(slots=bad))


def test_check_params_against_strategy_spec():
    good = RG.settings(cfg({"enabled": True, "up": {"strategy": {"support_period": 30, "exit_mode": "V2", "pullback_tol": 0.01}}}))
    RG.check_params(good, SPEC)
    for bad, msg in [({"leverage": 5}, "没有声明"), ({"support_period": 30.5}, "int"), ({"support_period": 2}, "int"),
                     ({"target_r": 50}, "float"), ({"exit_mode": "V9"}, "之一"), ({"target_r": True}, "float")]:
        with pytest.raises(ValueError, match=msg):
            RG.check_params(RG.settings(cfg({"enabled": True, "down": {"strategy": bad}})), SPEC)


def test_bot_start_checks_params_slots_and_exit_conflict():
    lim = {"fw_limits": {"risk_per_trade": 0.004, "max_open_risk": 0.02}}
    strat(config={**lim, **cfg({"enabled": True, "up": {"strategy": {"target_r": 4.0}}}, slots={"up": "trend", "down": "trend"})}).bot_start()
    with pytest.raises(ValueError, match="没有声明"):
        strat(config={**lim, **cfg({"enabled": True, "up": {"strategy": {"bogus": 1}}})}).bot_start()
    with pytest.raises(ValueError, match="槽位"):
        strat(config={**lim, **cfg(slots={"up": "range_bot", "down": None})}).bot_start()
    with pytest.raises(ValueError, match="只能设一处"):
        strat(config={**lim, "luk_exit": {"mode": "V1"}, **cfg({"enabled": True, "down": {"strategy": {"exit_mode": "V2"}}})}).bot_start()


# ------------------------------------------------------------------ 默认关闭：与 v2.35 逐行相同
@pytest.mark.parametrize("config", [{}, cfg({"enabled": False, "down": {"strategy": {"support_period": 30}}}),
                                    cfg({"enabled": True})])
def test_off_or_empty_overrides_match_v235(config):
    df = frame(regime=mixed_regime())
    old = signals(strat(OLD.MartinLukPullback), df.drop(columns="regime"))
    new = signals(strat(config=config), df)
    assert old["enter_long"].sum() > 5 and old["enter_short"].sum() > 5
    pd.testing.assert_frame_equal(old, new)


# ------------------------------------------------------------------ 入场参数按行取值
def test_entry_params_follow_each_rows_regime():
    df = frame(regime=mixed_regime())
    s = strat(config=cfg({"enabled": True, "down": {"strategy": {"support_period": 30, "stop_period": 8}}}))
    ind = s.populate_indicators(df, {"pair": PAIR})
    assert {"support_20", "support_30", "stop_low_4", "stop_low_8"} <= set(ind.columns)
    out = s.populate_entry_trend(ind, {"pair": PAIR})
    down = slice(200, 400)
    assert np.allclose(out["support"].iloc[down], ind["support_30"].iloc[down])
    assert np.allclose(out["support"].iloc[:200].dropna(), ind["support_20"].iloc[:200].dropna())
    assert np.allclose(out["stop_low"].iloc[down], ind["stop_low_8"].iloc[down])
    assert np.allclose(out["support"].iloc[400:520], ind["support_20"].iloc[400:520])      # 震荡、未知：原值
    # 上涨段的信号与 v2.35 完全相同（参数没变）
    old = signals(strat(OLD.MartinLukPullback), df.drop(columns="regime"))
    pd.testing.assert_frame_equal(old.iloc[:200], signals(s, df).iloc[:200])


def test_future_regime_does_not_change_past_signals():
    r = mixed_regime()
    s = strat(config=cfg({"enabled": True, "down": {"strategy": {"support_period": 30}}}))
    a = signals(s, frame(regime=r))
    r2 = r.copy()
    r2[300:] = RG.UP                                   # 改掉 300 以后的状态
    b = signals(s, frame(regime=r2))
    pd.testing.assert_frame_equal(a.iloc[:300], b.iloc[:300])


# ------------------------------------------------------------------ 槽位与入场计划
class Bare(F.FrameworkStrategy):
    timeframe = "1h"
    regime_slot = "trend"

    def populate_indicators(self, df, md):
        return df

    def populate_entry_trend(self, df, md):
        return df

    def populate_exit_trend(self, df, md):
        return df


def bare(config=None, runmode="backtest"):
    s = Bare.__new__(Bare)
    s.config = dict(config or {})
    s.dp = SimpleNamespace(runmode=SimpleNamespace(value=runmode), get_pair_dataframe=lambda p, tf: pd.DataFrame(),
                           get_analyzed_dataframe=lambda p, tf: (pd.DataFrame(), None))
    return s


def rows(states):
    n = len(states)
    return pd.DataFrame({"date": pd.date_range("2025-03-01", periods=n, freq="1h", tz="UTC"), "close": [100.0] * n,
                         "enter_long": [1] * n, "enter_short": [0] * n, "fw_stop": [99.0] * n})


def run_entry(s, states):
    s._add_regime_columns = lambda d, m: d.assign(regime=states)
    return s.advise_entry(rows(states), {"pair": PAIR})


def test_plan_records_regime_and_slots_leave_range_empty():
    st = [1.0, -1.0, 0.0, np.nan]
    out = run_entry(bare(), st)                                       # 默认：只记录状态，不拦
    assert out["enter_long"].tolist() == [1, 1, 1, 1]
    assert [F.decode_plan(t)["regime"] for t in out["enter_tag"]] == ["up", "down", "range", None]
    assert "|g=?" in out["enter_tag"][3]                             # v2.39 起后面还有 a=（单币趋势分桶）
    out = run_entry(bare(cfg(slots={"up": "trend", "down": "trend", "range": None})), st)
    assert out["enter_long"].tolist() == [1, 1, 0, 0]                 # 震荡空置；未知按 unknown = block
    out = run_entry(bare(cfg(slots={"up": "trend", "down": "trend", "range": None}, unknown="allow")), st)
    assert out["enter_long"].tolist() == [1, 1, 0, 1]
    out = run_entry(bare(cfg({"enabled": True, "unknown": "skip"})), st)
    assert out["enter_long"].tolist() == [1, 1, 1, 0]


def test_delay1_moves_regime_with_signal(monkeypatch):
    monkeypatch.setenv("S03_RESEARCH_OVERRIDES", '{"research_entry_delay_bars": 1}')
    s = bare()
    st = [-1.0, 1.0, 1.0]
    s._add_regime_columns = lambda d, m: d.assign(regime=st)
    df = rows(st)
    df["enter_long"] = [1, 0, 0]
    out = s.advise_entry(df, {"pair": PAIR})
    assert out["enter_long"].tolist() == [0, 1, 0]
    assert F.decode_plan(out["enter_tag"][1])["regime"] == "down"      # 信号那根 K 线的状态，不是推迟后那根


def test_old_tags_still_decode():
    p = F.decode_plan("fw|s=98|c=|t=1700000000|u=x|y")
    assert p["regime"] is None and p["user"] == "x|y"
    p = F.decode_plan(F.encode_plan(98, None, "2025-01-01", "luk", regime="d"))
    assert p["regime"] == "down" and p["user"] == "luk"


# ------------------------------------------------------------------ 离场与仓位：按开仓时的状态，持仓期间不变
class Tr:
    def __init__(self, tag, open_rate=100.0, stop=98.0, short=False):
        self.enter_tag, self.open_rate, self.is_short, self.amount = tag, open_rate, short, 100.0
        self.cd = {"stop_px": stop, "init_amount": 100.0}

    def get_custom_data(self, k):
        return self.cd.get(k)

    def set_custom_data(self, k, v):
        self.cd[k] = v


def tag(g):
    return F.encode_plan(98.0, None, "2025-01-01", "luk_pullback_proxy_v1", regime=g)


def test_exit_params_frozen_at_entry():
    s = strat(config=cfg({"enabled": True, "up": {"strategy": {"target_r": 4.0}},
                          "down": {"strategy": {"target_r": 2.0, "exit_mode": "V2"}}}))
    up, down, old = Tr(tag("u")), Tr(tag("d")), Tr("fw|s=98|c=|t=1700000000|u=luk")
    assert s.strategy_exit(PAIR, up, None, 107.9, None) is None
    assert s.strategy_exit(PAIR, up, None, 108.0, None) == "luk_4R_long"      # 100 + 4 × 2
    assert s.strategy_exit(PAIR, old, None, 106.0, None) == "luk_3R_long"     # 旧交易：原值 3R
    assert s.take_profit_legs(up) == [] and s.take_profit_legs(old) == []
    assert s.take_profit_legs(down) == [(2.0, M.TRIM_FRAC, "luk_trim_2R")]  # V2：+2R 卖出 15%
    assert s.strategy_exit(PAIR, Tr(tag("r")), None, 106.0, None) == "luk_3R_long"   # 震荡里开的（unknown allow 时）：原值
    off = strat()
    assert off.strategy_exit(PAIR, up, None, 106.0, None) == "luk_3R_long"   # 关闭：一律原值


def test_risk_scale_by_entry_regime():
    s = bare({"fw_limits": {"risk_per_trade": 0.01, "max_open_risk": 0.05},
              **cfg({"enabled": True, "down": {"risk_scale": 0.5}})})
    s.wallets = SimpleNamespace(get_total_stake_amount=lambda: 10_000.0)
    s.risk_scale = lambda now: (1.0, 1.0)
    F.Trade.get_trades_proxy = staticmethod(lambda **kw: [])
    stake = lambda g: s.custom_stake_amount(PAIR, pd.Timestamp("2025-03-01", tz="UTC"), 100.0, 0, 0, 1e9, 5,
                                            F.encode_plan(98.0, None, "2025-03-01", regime=g), "long")
    up, down, unk = stake("u"), stake("d"), stake("?")
    assert up > 0 and down == pytest.approx(up * 0.5) and unk == pytest.approx(up)


# ------------------------------------------------------------------ 复盘：按开仓时的行情拆分
def test_review_metrics_split_by_entry_regime():
    sys.path.insert(0, str(ROOT / "monitor"))
    import review_metrics as RM
    trades = [{"pair": "ETH/USDT:USDT", "profit_abs": 10.0, "close_date": "2025-03-02", "enter_tag": tag("u"), "is_short": False},
              {"pair": "ETH/USDT:USDT", "profit_abs": -5.0, "close_date": "2025-03-03", "enter_tag": tag("d"), "is_short": True},
              {"pair": "SOL/USDT:USDT", "profit_abs": 3.0, "close_date": "2025-03-04", "enter_tag": "fw|s=98|c=|t=1|u=x"}]
    m = RM.compute(RM.from_freqtrade(trades))
    assert set(m["by_regime"]) == {"上涨·long", "下跌·short", "未记录·long"}
    assert "开仓时行情" in RM.to_markdown(m, "t")
