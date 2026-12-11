"""v2.39：两级趋势的第二级——单币趋势分桶（fw_regime.asset，收盘 > EMA50 > EMA150 = 领先）。

用户设定（2026-12-11）：市场级用 fw_regime（BTC EMA50 + ADX），单币级用 Martin 的 close > EMA50 > EMA150 分桶，统一放在
fw_regime 里。框架只记录开仓时的分桶（入场计划 a=），不拦信号；复盘按分桶 × 方向拆分。
"""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "research"))
sys.path.insert(0, str(ROOT))
import framework_base as F  # noqa: E402
import fw_regime as RG  # noqa: E402
import matrix  # noqa: E402
from monitor import review_metrics as RM  # noqa: E402

PAIR = "ETH/USDT:USDT"


# ------------------------------------------------------------------ 配置
def test_asset_settings_default_and_validation():
    assert RG.settings({})["asset"] == {"fast": 50, "slow": 150}
    assert RG.settings({"fw_regime": {"asset": {"fast": 20}}})["asset"] == {"fast": 20, "slow": 150}
    for bad in ({"fast": 50, "slow": 50}, {"fast": 200, "slow": 150}, {"slow": 500}, {"mid": 3}, [50, 150],
                {"fast": 1.5}):
        with pytest.raises(ValueError):
            RG.settings({"fw_regime": {"asset": bad}})


# ------------------------------------------------------------------ 分桶
def daily(close, start="2025-01-01"):
    n = len(close)
    return pd.DataFrame({"date": pd.date_range(start, periods=n, freq="1D", tz="UTC"), "close": close})


def test_asset_bucket_rules():
    up = pd.Series(np.linspace(100, 200, 60))
    b = RG.asset_bucket(up, 5, 20)
    assert b[:19].isna().all() and (b[19:] == 1.0).all()           # 慢线有值前为未知；稳定上涨 = 领先
    down = pd.Series(np.linspace(200, 100, 60))
    assert (RG.asset_bucket(down, 5, 20)[19:] == -1.0).all()       # 稳定下跌 = 落后
    flat = pd.Series([100.0] * 60)
    assert (RG.asset_bucket(flat, 5, 20)[19:] == 0.0).all()        # 走平 = 中性
    assert [RG.asset_name(v) for v in (1.0, 0.0, -1.0, np.nan, None)] == ["leading", "neutral", "lagging", None, None]


def test_asset_bucket_uses_only_past_closes():
    c = pd.Series(np.linspace(100, 200, 80))
    full = RG.asset_bucket(c, 5, 20)
    c2 = c.copy()
    c2[60:] = 1.0                                                  # 改未来的收盘
    assert full[:60].equals(RG.asset_bucket(c2, 5, 20)[:60])


def test_daily_asset_aligns_without_lookahead():
    st = RG.settings({"fw_regime": {"asset": {"fast": 5, "slow": 20}}})
    d = daily(np.linspace(100, 200, 40))
    tab = RG.daily_asset(d, st)
    assert list(tab.columns) == ["date", "close", "regime"]
    dates = pd.Series(pd.date_range("2025-01-20", periods=48, freq="1h", tz="UTC"))
    a = RG.align(dates, tab, "1h")
    # 1 月 20 日（第 20 根日线，下标 19）的分桶在 1 月 21 日 00:00 收盘，从开盘时间 20 日 23:00 的 1h K 线起可用
    assert np.isnan(a[:23]).all() and a[23] == 1.0


# ------------------------------------------------------------------ 框架：regime_asset 列与入场计划 a=
class Bare(F.FrameworkStrategy):
    timeframe = "1h"
    regime_slot = "trend"

    def populate_indicators(self, df, md):
        return df

    def populate_entry_trend(self, df, md):
        return df

    def populate_exit_trend(self, df, md):
        return df


def bare(config=None, dailies=None):
    s = Bare.__new__(Bare)
    s.config = dict(config or {})
    dailies = dailies or {}
    s.dp = SimpleNamespace(runmode=SimpleNamespace(value="backtest"),
                           get_pair_dataframe=lambda p, tf: dailies.get(p, pd.DataFrame()),
                           get_analyzed_dataframe=lambda p, tf: (pd.DataFrame(), None))
    return s


def rows(n, start="2025-03-01"):
    return pd.DataFrame({"date": pd.date_range(start, periods=n, freq="1h", tz="UTC"), "close": [100.0] * n,
                         "enter_long": [1] * n, "enter_short": [0] * n, "fw_stop": [99.0] * n})


def test_plan_encodes_and_decodes_asset():
    t = F.encode_plan(98, None, "2025-01-01", "mine", regime="u", asset="l")
    p = F.decode_plan(t)
    assert p["asset"] == "leading" and p["regime"] == "up" and p["user"] == "mine"
    assert F.decode_plan(F.encode_plan(98, None, "2025-01-01", "x", asset="?"))["asset"] is None
    assert F.decode_plan("fw|s=98|c=|t=1700000000|g=u|u=a=l")["asset"] is None    # 用户标签里的 a= 不算


def test_asset_column_from_pair_daily_and_recorded_in_plan():
    d = daily(np.linspace(100, 200, 200), start="2024-08-01")
    s = bare(cfg := {"fw_regime": {"asset": {"fast": 5, "slow": 20}}}, {PAIR: d})
    df = s._add_asset_column(rows(5), PAIR)
    assert (df["regime_asset"] == 1.0).all()
    s._add_regime_columns = lambda x, m: s._add_asset_column(x.assign(regime=1.0), m["pair"])
    out = s.advise_entry(rows(3), {"pair": PAIR})
    assert out["enter_long"].tolist() == [1, 1, 1]                 # 只记录，不拦
    assert {F.decode_plan(t)["asset"] for t in out["enter_tag"]} == {"leading"}
    assert cfg["fw_regime"]["asset"]["fast"] == 5


def test_asset_unknown_when_no_daily_data():
    s = bare()
    df = s._add_asset_column(rows(3), PAIR)
    assert df["regime_asset"].isna().all()
    s._add_regime_columns = lambda x, m: s._add_asset_column(x.assign(regime=1.0), m["pair"])
    out = s.advise_entry(rows(3), {"pair": PAIR})
    assert out["enter_long"].tolist() == [1, 1, 1]
    assert all("|a=?" in t for t in out["enter_tag"])


def test_delay1_moves_asset_with_signal(monkeypatch):
    monkeypatch.setenv("S03_RESEARCH_OVERRIDES", '{"research_entry_delay_bars": 1}')
    s = bare()
    s._add_regime_columns = lambda d, m: d.assign(regime=1.0, regime_asset=[-1.0, 1.0, 1.0])
    df = rows(3)
    df["enter_long"] = [1, 0, 0]
    out = s.advise_entry(df, {"pair": PAIR})
    assert out["enter_long"].tolist() == [0, 1, 0]
    assert F.decode_plan(out["enter_tag"][1])["asset"] == "lagging"   # 信号那根 K 线的分桶


# ------------------------------------------------------------------ 复盘
def test_review_metrics_by_asset():
    tags = ["fw|s=98|c=|t=1|g=u|a=l|u=x", "fw|s=98|c=|t=1|g=u|a=g|u=x", "fw|s=98|c=|t=1|g=u|u=x", "plain"]
    trades = [{"trade_id": i, "pair": "ETH/USDT:USDT", "profit_abs": p, "enter_tag": t, "is_short": False,
               "close_date": f"2025-01-0{i + 1}"} for i, (t, p) in enumerate(zip(tags, [5.0, -2.0, 1.0, 1.0]))]
    rows_ = RM.from_freqtrade(trades)
    assert [r["asset"] for r in rows_] == ["领先", "落后", "未记录", "未记录"]
    m = RM.compute(rows_)
    assert set(m["by_asset"]) == {"领先·long", "落后·long", "未记录·long"}


def test_matrix_breakdown_by_asset():
    tf = pd.DataFrame([("l", False, 10.0, 1.0), ("g", True, -4.0, -0.4), ("", False, 1.0, None)],
                      columns=["asset", "is_short", "pnl", "R"])
    b = matrix.regime_breakdown(tf, "asset")
    assert set(b) == {"leading·long", "lagging·short", "unrecorded·long"}
    assert matrix._entry_regime("fw|s=99|c=|g=u|a=n|u=mine", "a") == "n"


def test_metrics_cli_passes_by_asset(monkeypatch, tmp_path):
    monkeypatch.setenv("S03FT_INBOX", str(tmp_path))
    import s03ft.cli as c

    importlib.reload(c)
    (tmp_path / "metrics.json").write_text(json.dumps({"total": {"n": 1}, "by_coin": {},
                                                       "by_asset": {"领先·long": {"n": 1}}}), "utf-8")
    assert c.metrics_info()["by_asset"] == {"领先·long": {"n": 1}}
