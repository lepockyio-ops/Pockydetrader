"""v2.39：框架层选币选股（fw_selection，默认关闭；原分支草稿 v2.35 luk_selection）。

规则来自知识库 ML05（Martin Luk 字幕）：流动性排名、EMA50/150 趋势分桶、强势日（Potent）、不追延伸、止损上限、广度、优先级。
股票合约和加密货币用同一套规则，排名只在同一资产类别内比较。这里只测规则实现与防前视，不代表规则有效。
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

import fw_selection as L  # noqa: E402
import fw_regime as RG  # noqa: E402
from MartinLukPullback import MartinLukPullback  # noqa: E402

DAYS = 260
D0 = pd.Timestamp("2026-01-01", tz="UTC")


def daily(drift: float, vol: float = 1000.0, spike_day: int | None = None, spike: float = 0.0) -> pd.DataFrame:
    """日线：每天按 drift 涨跌，spike_day 那天额外 spike 涨跌幅、成交量 ×5。"""
    r = np.full(DAYS, drift)
    v = np.full(DAYS, vol)
    if spike_day is not None:
        r[spike_day] += spike
        v[spike_day] *= 5
    c = 100 * np.cumprod(1 + r)
    return pd.DataFrame({"date": pd.date_range(D0, periods=DAYS, freq="1D"), "open": c, "high": c * 1.02,
                         "low": c * 0.98, "close": c, "volume": v})


SPIKE = DAYS - 8
UNIVERSE = {
    "AAA/USDT:USDT": daily(0.004, 9000, SPIKE, 0.12),     # 最活跃的上涨币，8 天前强势日
    "BBB/USDT:USDT": daily(0.003, 5000),
    "CCC/USDT:USDT": daily(0.003, 3000),
    "DDD/USDT:USDT": daily(0.002, 50),
    "EEE/USDT:USDT": daily(-0.004, 40000, SPIKE, -0.12),   # 活跃的下跌币，8 天前大跌日
    "FFF/USDT:USDT": daily(-0.003, 200),
}


def hourly(n: int = 30) -> pd.DataFrame:
    """最后一根日线收盘后的 1 小时 K 线（日线 D 的值在 D+1 00:00 起可用）。"""
    start = D0 + pd.Timedelta(days=DAYS)
    c = np.full(n, 100.0)
    return pd.DataFrame({"date": pd.date_range(start, periods=n, freq="1h"), "open": c, "high": c, "low": c,
                         "close": c, "volume": np.full(n, 1.0)})


def strat(sel: dict | None = None, data: dict | None = None, classes=None):
    s = MartinLukPullback.__new__(MartinLukPullback)
    s.config = {"fw_selection": sel} if sel is not None else {}
    data = UNIVERSE if data is None else data
    s.dp = SimpleNamespace(get_pair_dataframe=lambda p, tf: data.get(p, pd.DataFrame()).copy(),
                           current_whitelist=lambda: list(data), runmode=SimpleNamespace(value="backtest"))
    if classes:
        s.position_class = lambda p: classes.get(p, "crypto")
    L.SelectionMixin._sel_cache.clear()
    return s


def signals(df: pd.DataFrame, side: str = "long", stop_pct: float = 0.01) -> pd.DataFrame:
    df = df.copy()
    df["enter_long"], df["enter_short"], df["enter_tag"] = 0, 0, ""
    df["fw_stop"], df["fw_entry_cap"] = np.nan, np.nan
    col = "enter_long" if side == "long" else "enter_short"
    df[col] = 1
    df["enter_tag"] = "x"
    df["fw_stop"] = df["close"] * (1 - stop_pct if side == "long" else 1 + stop_pct)
    df["fw_entry_cap"] = df["close"]
    return df


LOOSE = {"enabled": True, "extension": {"max_ext_adr": 20}, "potent": {"top_pct": 20}}   # 只有 6 个币：强势日取前 20%；放宽“不追延伸”，单独测它


# ------------------------------------------------------------------ 配置
def test_default_off_and_validation():
    assert L.selection_settings({})["enabled"] is False
    st = L.selection_settings({"fw_selection": {"enabled": True, "liquidity": {"top_pct": 30}}})
    assert st["liquidity"]["top_pct"] == 30 and st["liquidity"]["days"] == 20
    for bad in ({"foo": 1}, {"enabled": "yes"}, {"rules": ["magic"]}, {"liquidity": {"top_pct": 0}},
                {"trend": {"fast": 150, "slow": 50}}, {"liquidity": {"x": 1}}, {"classes": "crypto"},
                {"breadth": {"long_min": 2}}):
        with pytest.raises(ValueError):
            L.selection_settings({"fw_selection": bad})


def test_disabled_keeps_signals_unchanged():
    s = strat()
    df = signals(hourly())
    out = s._apply_selection(df.copy(), "DDD/USDT:USDT")
    pd.testing.assert_frame_equal(out, df)


# ------------------------------------------------------------------ 日线特征与横截面
def test_trend_buckets_use_ema50_over_ema150():
    st = L.selection_settings({})
    up = L.daily_features(UNIVERSE["BBB/USDT:USDT"], st)
    dn = L.daily_features(UNIVERSE["FFF/USDT:USDT"], st)
    assert up["bucket"].iloc[:140].isna().all()                  # EMA150 还没形成：未知
    assert up["bucket"].iloc[-1] == 1 and dn["bucket"].iloc[-1] == -1


def test_cross_section_ranks_breadth_and_potent():
    st = L.selection_settings({"fw_selection": {"potent": {"top_pct": 20}}})
    feats = {p: L.daily_features(d, st) for p, d in UNIVERSE.items()}
    tab = L.cross_section(feats, st)
    last = {p: t.iloc[-1] for p, t in tab.items()}
    assert last["AAA/USDT:USDT"]["sel_liq_pct"] == pytest.approx(1 / 6)       # 成交额最高
    assert last["DDD/USDT:USDT"]["sel_liq_pct"] == pytest.approx(1.0)
    assert last["AAA/USDT:USDT"]["sel_lead"] == pytest.approx(4 / 6)
    assert last["AAA/USDT:USDT"]["sel_lag"] == pytest.approx(2 / 6)
    assert last["AAA/USDT:USDT"]["sel_pot_long"] == 1 and last["BBB/USDT:USDT"]["sel_pot_long"] == 0
    assert last["EEE/USDT:USDT"]["sel_pot_short"] == 1 and last["FFF/USDT:USDT"]["sel_pot_short"] == 0
    # 强势日超过 lookback 天就失效
    st2 = L.selection_settings({"fw_selection": {"potent": {"lookback_days": 5, "top_pct": 20}}})
    tab2 = L.cross_section({p: L.daily_features(d, st2) for p, d in UNIVERSE.items()}, st2)
    assert tab2["AAA/USDT:USDT"].iloc[-1]["sel_pot_long"] == 0


def test_no_lookahead_future_days_do_not_change_past():
    st = L.selection_settings({})
    cut = DAYS - 20
    full = L.cross_section({p: L.daily_features(d, st) for p, d in UNIVERSE.items()}, st)
    part = L.cross_section({p: L.daily_features(d.iloc[:cut], st) for p, d in UNIVERSE.items()}, st)
    cols = [c for c in full["AAA/USDT:USDT"].columns if c != "date"]
    for p in UNIVERSE:
        pd.testing.assert_frame_equal(full[p].iloc[:cut][cols].reset_index(drop=True),
                                      part[p][cols].reset_index(drop=True), check_dtype=False)


def test_daily_value_only_after_daily_close():
    """D 日的选股结果要到 D+1 00:00 才能用：D 日当天的小时线看到的是 D−1 的结果。"""
    data = {p: d.copy() for p, d in UNIVERSE.items()}
    s = strat({**LOOSE, "rules": ["trend"]}, data)
    df = signals(hourly(23))
    df["date"] = df["date"] - pd.Timedelta(days=1)               # 最后一根日线当天 00:00–22:00（23:00 那根与日线同时收盘，可以看到）
    out = s._apply_selection(df.copy(), "AAA/USDT:USDT")
    merged_dates = out["sel_bucket_1d"].notna()
    assert merged_dates.all()
    # 把最后一根日线改成暴跌：当天的小时线不受影响（看不到当天收盘）
    data["AAA/USDT:USDT"].loc[DAYS - 1, ["close", "low", "open", "high"]] = 1.0
    s2 = strat({**LOOSE, "rules": ["trend"]}, data)
    out2 = s2._apply_selection(df.copy(), "AAA/USDT:USDT")
    pd.testing.assert_series_equal(out["enter_long"], out2["enter_long"])
    late = signals(hourly(2))
    late["date"] = late["date"] - pd.Timedelta(hours=1)           # 最后一根日线当天 23:00 与次日 00:00
    assert strat({**LOOSE, "rules": ["trend"]}, data)._apply_selection(late, "AAA/USDT:USDT")["enter_long"].eq(0).all()


# ------------------------------------------------------------------ 端到端（股票与加密同一规则）
def test_leader_long_kept_with_priority_and_laggard_dropped():
    s = strat(LOOSE)
    out = s._apply_selection(signals(hourly()), "AAA/USDT:USDT")
    assert out["enter_long"].eq(1).all() and out["fw_priority"].notna().all()
    out_b = strat(LOOSE)._apply_selection(signals(hourly()), "BBB/USDT:USDT")    # 没有强势日
    assert out_b["enter_long"].eq(0).all() and out_b["enter_tag"].eq("").all() and out_b["fw_stop"].isna().all()
    out_d = strat({**LOOSE, "rules": ["liquidity"]})._apply_selection(signals(hourly()), "DDD/USDT:USDT")   # 流动性最差
    assert out_d["enter_long"].eq(0).all()


def test_short_side_mirrors():
    out = strat(LOOSE)._apply_selection(signals(hourly(), "short"), "EEE/USDT:USDT")
    assert out["enter_short"].eq(1).all()
    out2 = strat(LOOSE)._apply_selection(signals(hourly(), "short"), "AAA/USDT:USDT")   # 上涨趋势不能做空
    assert out2["enter_short"].eq(0).all()


def test_stop_cap_and_extension():
    s = strat({"enabled": True, "rules": ["stop_cap"]})
    assert s._apply_selection(signals(hourly(), stop_pct=0.01), "AAA/USDT:USDT")["enter_long"].eq(1).all()
    s = strat({"enabled": True, "rules": ["stop_cap"]})
    assert s._apply_selection(signals(hourly(), stop_pct=0.035), "AAA/USDT:USDT")["enter_long"].eq(0).all()  # > 3%
    s = strat({"enabled": True, "rules": ["stop_cap"], "stop_cap": {"adr_frac": 0.1}})                      # 0.1 × ADR 约 0.4%
    assert s._apply_selection(signals(hourly(), stop_pct=0.01), "AAA/USDT:USDT")["enter_long"].eq(0).all()
    st = L.selection_settings({"fw_selection": {"enabled": True, "rules": ["extension"]}})
    tab = L.cross_section({p: L.daily_features(d, st) for p, d in UNIVERSE.items()}, st)["AAA/USDT:USDT"]
    e9, adr = tab["sel_ema_ext"].iloc[-1], tab["sel_adr"].iloc[-1]
    df = signals(hourly(2))
    df["close"] = [e9 * (1 + 0.4 * adr), e9 * (1 + 0.6 * adr)]                 # 0.5 × ADR 以内 / 以外
    df["fw_stop"] = df["close"] * 0.99
    out = strat({"enabled": True, "rules": ["extension"]})._apply_selection(df, "AAA/USDT:USDT")
    assert out["enter_long"].tolist() == [1, 0]


def test_ranks_stay_within_asset_class_and_classes_scope():
    data = {**UNIVERSE, "TSLA/USDT:USDT": daily(0.004, 10, SPIKE, 0.12),       # 成交额远小于加密货币
            "NVDA/USDT:USDT": daily(0.004, 1)}
    classes = {"TSLA/USDT:USDT": "us_equity", "NVDA/USDT:USDT": "us_equity"}
    # 同类别只有 2 个（少于 min_universe 5）：横截面规则不可靠 → 不开仓
    s = strat({**LOOSE, "rules": ["liquidity"]}, data, classes)
    assert s._apply_selection(signals(hourly()), "TSLA/USDT:USDT")["enter_long"].eq(0).all()
    s = strat({**LOOSE, "rules": ["liquidity"], "min_universe": 2}, data, classes)
    assert s._apply_selection(signals(hourly()), "TSLA/USDT:USDT")["enter_long"].eq(1).all()   # 在美股类别里排第 1（前 50%）
    s = strat({**LOOSE, "rules": ["liquidity"], "min_universe": 2}, data, classes)
    assert s._apply_selection(signals(hourly()), "NVDA/USDT:USDT")["enter_long"].eq(0).all()
    # classes 只限加密货币：美股合约不受过滤
    s = strat({**LOOSE, "classes": ["crypto"]}, data, classes)
    assert s._apply_selection(signals(hourly()), "TSLA/USDT:USDT")["enter_long"].eq(1).all()


def test_missing_history_blocks():
    short = {p: d.iloc[:100].copy() for p, d in UNIVERSE.items()}               # 不够 150 根日线
    s = strat({**LOOSE, "rules": ["trend"]}, short)
    df = signals(hourly())
    df["date"] = df["date"] - pd.Timedelta(days=DAYS - 100)
    assert s._apply_selection(df, "AAA/USDT:USDT")["enter_long"].eq(0).all()
    s = strat(LOOSE, {})
    assert s._apply_selection(signals(hourly()), "AAA/USDT:USDT")["enter_long"].eq(0).all()   # 取不到日线


def test_framework_applies_selection_for_every_strategy(monkeypatch):
    """v2.39：选股由框架在 advise_entry 里调用（策略自己不用调），信号之后、入场计划之前。"""
    s = strat()
    seen = []
    monkeypatch.setattr(MartinLukPullback, "_apply_selection", lambda self, df, pair: seen.append(pair) or df)
    monkeypatch.setattr(MartinLukPullback, "populate_entry_trend", lambda self, df, md: signals(df))
    s.config = {"exchange": {"pair_whitelist": ["AAA/USDT:USDT"]}}
    out = s.advise_entry(hourly(), {"pair": "AAA/USDT:USDT"})
    assert seen == ["AAA/USDT:USDT"] and out["enter_tag"].str.startswith("fw|").all()


def test_trend_rule_uses_fw_regime_asset_definition():
    """v2.39：单币趋势只有一套定义：fw_selection 的 trend 规则用 fw_regime.asset。"""
    st = L.selection_settings({"fw_regime": {"asset": {"fast": 20, "slow": 60}}})
    assert st["trend"] == {"fast": 20, "slow": 60}
    f = L.daily_features(UNIVERSE["BBB/USDT:USDT"], st)
    ref = RG.asset_bucket(UNIVERSE["BBB/USDT:USDT"]["close"], 20, 60)
    pd.testing.assert_series_equal(f["bucket"], ref, check_names=False)
    with pytest.raises(ValueError, match="改名"):
        L.selection_settings({"luk_selection": {"enabled": True}})


# ------------------------------------------------------------------ pandas 3 + freqtrade 真实时间戳（毫秒单位）
def ft_frame(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    """走 freqtrade 自己的 K 线转换（ohlcv_to_dataframe），得到和回测 / 前视检查完全相同的列类型（date 为毫秒单位）。"""
    from freqtrade.data.converter import ohlcv_to_dataframe
    raw = [[int(pd.Timestamp(r.date).timestamp() * 1000), r.open, r.high, r.low, r.close, r.volume] for r in df.itertuples()]
    out = ohlcv_to_dataframe(raw, tf, "X/USDT:USDT", fill_missing=False, drop_incomplete=False)
    return out.drop(columns=[c for c in out.columns if c not in df.columns])


def test_freqtrade_millisecond_timestamps_do_not_crash_and_match():
    """回归：pandas 3 下 freqtrade 的 date 是 datetime64[ms]，日线加 Timedelta 后变成 us，merge_asof 曾因单位不同报 MergeError。"""
    ms_data = {p: ft_frame(d, "1d") for p, d in UNIVERSE.items()}
    UP = "AAA/USDT:USDT"
    assert str(ms_data[UP]["date"].dtype).startswith("datetime64[ms")
    h = hourly()
    h_ms = ft_frame(h, "1h")
    assert str(h_ms["date"].dtype).startswith("datetime64[ms")
    a = strat(LOOSE)._apply_selection(signals(h), UP)
    b = strat(LOOSE, ms_data)._apply_selection(signals(h_ms), UP)
    assert b["enter_long"].eq(1).all()
    pd.testing.assert_series_equal(a["enter_long"], b["enter_long"])
    pd.testing.assert_series_equal(a["fw_priority"], b["fw_priority"])
