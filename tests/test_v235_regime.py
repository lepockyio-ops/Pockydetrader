"""v2.35：行情状态（上涨 / 下跌 / 震荡）模块 fw_regime 与框架接入。

默认只算不拦：gate 关闭时信号必须与改动前完全一致。阈值都是示例值，测试只验证逻辑，不代表收益。
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
import framework_base as F  # noqa: E402
import fw_regime as RG  # noqa: E402

ST = RG.settings({})


def daily(closes, start="2025-01-01", spread=0.01):
    c = np.asarray(closes, dtype=float)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"date": pd.date_range(start, periods=len(c), freq="1D", tz="UTC"), "open": o,
                         "high": np.maximum(o, c) * (1 + spread), "low": np.minimum(o, c) * (1 - spread),
                         "close": c, "volume": 1.0})


def trend(n, start=100.0, step=0.01):
    return start * (1 + step) ** np.arange(n)


# ------------------------------------------------------------------ 配置
def test_settings_defaults_and_validation():
    assert ST["gate"] is False and ST["ema"] == 50 and ST["adx_min"] == 20 and ST["confirm_days"] == 2
    assert RG.settings({"fw_regime": {"allow": {"range": []}}})["allow"] == {"up": ["long"], "down": ["short"], "range": []}
    for bad in ({"fw_regime": "on"}, {"fw_regime": {"x": 1}}, {"fw_regime": {"gate": 1}},
                {"fw_regime": {"allow": {"sideways": []}}}, {"fw_regime": {"allow": {"up": ["buy"]}}},
                {"fw_regime": {"unknown": "skip"}}, {"fw_regime": {"crypto_reference": "eth"}},
                {"fw_regime": {"ema": 1}}, {"fw_regime": {"confirm_days": 0}}, {"fw_regime": {"adx_min": 120}}):
        with pytest.raises(ValueError, match="fw_regime"):
            RG.settings(bad)


# ------------------------------------------------------------------ 指标
def test_adx_matches_talib():
    talib = pytest.importorskip("talib")
    rng = np.random.default_rng(1)
    d = daily(100 * np.exp(np.cumsum(rng.normal(0, 0.02, 400))), spread=0.015)
    ours = RG.adx(d, 14).to_numpy()
    ref = talib.ADX(d["high"].to_numpy(), d["low"].to_numpy(), d["close"].to_numpy(), 14)
    # TA-Lib 用前 n 个值的和做种子，这里用指数平滑起步：早期不同，几倍周期之后一致
    assert np.allclose(ours[150:], ref[150:], rtol=1e-3, atol=0.05)


def test_states_on_clear_trends_and_flat_market():
    n = 200
    up = RG.daily_regime(daily(trend(n)), ST)["regime"]
    down = RG.daily_regime(daily(trend(n, step=-0.01)), ST)["regime"]
    rng = np.random.default_rng(3)
    flat = RG.daily_regime(daily(100 + rng.normal(0, 0.3, n), spread=0.004), ST)["regime"]
    w = RG.warmup_days(ST)
    assert up.iloc[:w].isna().all() and down.iloc[:w].isna().all()      # 历史不够：未知
    assert (up.iloc[w + 2:] == RG.UP).all()
    assert (down.iloc[w + 2:] == RG.DOWN).all()
    assert (flat.iloc[w + 2:] == RG.RANGE).mean() > 0.9


def test_confirm_needs_consecutive_days():
    raw = pd.Series([np.nan, 1, 1, 0, 1, 0, 0, -1, -1, np.nan, -1, -1])
    out = RG.confirm(raw, 2).tolist()
    # 第一次确认要 2 天；单日变成 0 不切换；连续 2 天 0 才切换；NaN 重新开始
    want = [np.nan, np.nan, 1, 1, 1, 1, 0, 0, -1, np.nan, np.nan, -1]
    assert np.allclose(np.array(out, dtype=float), np.array(want, dtype=float), equal_nan=True)
    assert np.allclose(RG.confirm(raw, 1).to_numpy(), raw.to_numpy(), equal_nan=True)


def test_allowed_mapping():
    on = RG.settings({"fw_regime": {"gate": True}})
    assert RG.allowed(1.0, False, on) and not RG.allowed(1.0, True, on)
    assert RG.allowed(-1.0, True, on) and not RG.allowed(-1.0, False, on)
    assert RG.allowed(0.0, True, on) and RG.allowed(0.0, False, on)
    assert not RG.allowed(float("nan"), False, on)
    assert RG.allowed(float("nan"), False, {**on, "unknown": "allow"})


# ------------------------------------------------------------------ 框架接入
class S(F.FrameworkStrategy):
    timeframe = "1h"
    is_template = False

    def populate_indicators(self, df, md):
        return df

    def populate_entry_trend(self, df, md):
        return df

    def populate_exit_trend(self, df, md):
        return df


BTC_D = daily(np.r_[trend(150), trend(90, start=trend(150)[-1], step=-0.01)], start="2025-01-01")


def strat(config=None, dailies=None):
    s = S.__new__(S)
    s.config = dict(config or {})
    data = {"BTC/USDT:USDT": BTC_D, **(dailies or {})}
    s.dp = SimpleNamespace(get_pair_dataframe=lambda p, tf: data.get(p, pd.DataFrame()).copy(),
                           get_analyzed_dataframe=lambda p, tf: (pd.DataFrame(), None),
                           runmode=SimpleNamespace(value="backtest"), current_whitelist=lambda: [])
    return s


def hourly(start, hours, long=1, short=1):
    n = hours
    return pd.DataFrame({"date": pd.date_range(start, periods=n, freq="1h", tz="UTC"), "close": [100.0] * n,
                         "enter_long": [long] * n, "enter_short": [short] * n,
                         "fw_stop": [99.0] * n})


def test_reference_pair():
    s = strat()
    assert s.regime_reference("ETH/USDT:USDT") == "BTC/USDT:USDT"
    assert strat({"fw_regime": {"crypto_reference": "pair"}}).regime_reference("ETH/USDT:USDT") == "ETH/USDT:USDT"
    s.asset_class = lambda p: "us_equity" if p.startswith("NVDA") else None
    assert s.regime_reference("NVDA/USDT:USDT") == "NVDA/USDT:USDT"


def test_column_is_point_in_time():
    """D 日的状态只在 D 日日线收盘后（1h 的 D 日 23:00 那根收盘时）出现；改掉未来日线不影响过去的值。"""
    s = strat()
    reg = RG.daily_regime(BTC_D, ST).set_index("date")["regime"]
    day = pd.Timestamp("2025-06-10", tz="UTC")
    df = s._add_regime_columns(hourly(day, 48, 0, 0), {"pair": "ETH/USDT:USDT"})
    r = df.set_index("date")["regime"]
    prev = reg[day - pd.Timedelta(days=1)]
    assert (r[day: day + pd.Timedelta(hours=22)] == prev).all()            # D 日 00:00–22:00：还是 D-1 的状态
    assert r[day + pd.Timedelta(hours=23)] == reg[day]                       # D 日 23:00 那根收盘 = D 日日线收盘
    cut = BTC_D[BTC_D["date"] <= day + pd.Timedelta(days=1)]
    df2 = strat(dailies={"BTC/USDT:USDT": cut})._add_regime_columns(hourly(day, 48, 0, 0), {"pair": "ETH/USDT:USDT"})
    assert np.allclose(df["regime"].to_numpy()[:24], df2["regime"].to_numpy()[:24], equal_nan=True)


def test_gate_off_keeps_signals_and_adds_column():
    s = strat()
    df = hourly("2025-05-20", 5)          # BTC 上涨段
    out = s.advise_entry(df.copy(), {"pair": "ETH/USDT:USDT"})
    assert "regime" in out and (out["regime"] == RG.UP).all()
    assert out["enter_long"].tolist() == [1] * 5 and out["enter_short"].tolist() == [1] * 5


def test_gate_on_clears_counter_trend_and_unknown():
    s = strat({"fw_regime": {"gate": True}})
    up = s.advise_entry(hourly("2025-05-20", 5), {"pair": "ETH/USDT:USDT"})
    assert up["enter_long"].tolist() == [1] * 5 and up["enter_short"].tolist() == [0] * 5
    down = s.advise_entry(hourly("2025-08-25", 5), {"pair": "ETH/USDT:USDT"})
    assert (down["regime"] == RG.DOWN).all()
    assert down["enter_long"].tolist() == [0] * 5 and down["enter_short"].tolist() == [1] * 5
    early = s.advise_entry(hourly("2025-02-01", 5), {"pair": "ETH/USDT:USDT"})     # 日线不够：未知 → 不开
    assert early["regime"].isna().all() and early["enter_long"].sum() == 0 and early["enter_short"].sum() == 0
    nodata = strat({"fw_regime": {"gate": True}}, dailies={"BTC/USDT:USDT": pd.DataFrame()})
    out = nodata.advise_entry(hourly("2025-05-20", 3), {"pair": "ETH/USDT:USDT"})
    assert out["enter_long"].sum() == 0 and out["enter_short"].sum() == 0
    loose = strat({"fw_regime": {"gate": True, "unknown": "allow"}}).advise_entry(hourly("2025-02-01", 3), {"pair": "ETH/USDT:USDT"})
    assert loose["enter_long"].sum() == 3


def test_bot_start_validates_regime_settings():
    s = strat({"fw_regime": {"gate": "yes"}, "fw_limits": {"risk_per_trade": 0.005, "max_open_risk": 0.02}})
    with pytest.raises(ValueError, match="fw_regime"):
        s.bot_start()


@pytest.mark.parametrize("tf", ["5m", "1h", "4h"])
def test_align_matches_freqtrade_merge(tf):
    from freqtrade.strategy import merge_informative_pair
    reg = RG.daily_regime(BTC_D, ST)
    dates = pd.Series(pd.date_range("2025-05-01", "2025-07-01", freq=tf.replace("m", "min"), tz="UTC"))
    ref = merge_informative_pair(pd.DataFrame({"date": dates}), reg, tf, "1d", ffill=True)["regime_1d"].to_numpy(dtype=float)
    assert np.allclose(RG.align(dates, reg, tf), ref, equal_nan=True)
