"""v2.49（全量审核 A7）：市场广度。同类别白名单里领先 / 落后的占比 → broad_up / mixed / broad_down。

阈值都是示例值（30% / 30%，至少 5 个），测试只验证逻辑，不代表收益。默认只记录；combine 打开才改写 regime。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "user_data" / "strategies", ROOT / "research", ROOT):
    sys.path.insert(0, str(p))
import framework_base as F  # noqa: E402
import fw_regime as RG  # noqa: E402
import matrix  # noqa: E402
from monitor import review_metrics as RM  # noqa: E402

ST = RG.settings({"fw_regime": {"asset": {"fast": 5, "slow": 20}}})


def daily(close, start="2025-01-01"):
    c = np.asarray(close, dtype=float)
    return pd.DataFrame({"date": pd.date_range(start, periods=len(c), freq="1D", tz="UTC"), "open": c, "high": c * 1.01,
                         "low": c * 0.99, "close": c, "volume": 1.0})


UP = np.linspace(100, 200, 60)
DOWN = np.linspace(200, 100, 60)
FLAT = np.full(60, 100.0)


def test_settings_default_and_validation():
    assert RG.settings({})["breadth"] == {"long_min": 0.3, "short_min": 0.3, "min_universe": 5, "combine": False}
    for bad in ({"long_min": 0}, {"short_min": 1.0}, {"min_universe": 1}, {"combine": "yes"}, {"x": 1}, [0.3]):
        with pytest.raises(ValueError):
            RG.settings({"fw_regime": {"breadth": bad}})


def test_daily_breadth_states():
    up = RG.daily_breadth({f"P{i}": daily(UP) for i in range(5)}, ST)
    assert up["regime"][:19].isna().all() and (up["regime"][19:] == 1.0).all() and (up["lead"][19:] == 1.0).all()
    dn = RG.daily_breadth({f"P{i}": daily(DOWN) for i in range(5)}, ST)
    assert (dn["regime"][19:] == -1.0).all()
    mixed = RG.daily_breadth({**{f"U{i}": daily(UP) for i in range(3)}, **{f"D{i}": daily(DOWN) for i in range(3)}}, ST)
    assert (mixed["regime"][19:] == 0.0).all()                       # 领先、落后都 ≥ 30% = 分化
    flat = RG.daily_breadth({f"P{i}": daily(FLAT) for i in range(5)}, ST)
    assert (flat["regime"][19:] == 0.0).all()                        # 都中性 = 分化
    few = RG.daily_breadth({f"P{i}": daily(UP) for i in range(4)}, ST)
    assert few["regime"].isna().all()                                # 少于 min_universe = 未知
    assert [RG.breadth_name(v) for v in (1.0, 0.0, -1.0, np.nan)] == ["broad_up", "mixed", "broad_down", None]


def test_daily_breadth_uses_only_past():
    d = {f"P{i}": daily(np.r_[UP, DOWN]) for i in range(5)}
    full = RG.daily_breadth(d, ST)
    cut = RG.daily_breadth({k: v.iloc[:70] for k, v in d.items()}, ST)
    assert np.allclose(full["regime"][:70].to_numpy(), cut["regime"].to_numpy(), equal_nan=True)


def test_combine_breadth():
    r = RG.combine_breadth([RG.UP, RG.UP, RG.DOWN, RG.DOWN, RG.RANGE, RG.UP, np.nan], [1, 0, -1, 1, -1, np.nan, 1])
    assert np.allclose(r, [RG.UP, RG.RANGE, RG.DOWN, RG.RANGE, RG.RANGE, RG.UP, np.nan], equal_nan=True)


def test_plan_roundtrip():
    tag = F.encode_plan(98.0, None, 1, "mine", regime="u", vol="h", breadth="m", route="Trend")
    assert "|v=h|b=m|k=Trend|u=mine" in tag
    p = F.decode_plan(tag)
    assert (p["breadth"], p["vol"], p["route"], p["user"]) == ("mixed", "high", "Trend", "mine")
    assert F.decode_plan(F.encode_plan(98.0, None, 1))["breadth"] is None


class S(F.FrameworkStrategy):
    timeframe = "1h"
    is_template = False

    def populate_indicators(self, df, md):
        return df

    def populate_entry_trend(self, df, md):
        return df

    def populate_exit_trend(self, df, md):
        return df


def strat(config=None, members=None, btc=UP):
    s = S.__new__(S)
    s.config = {"fw_regime": {"asset": {"fast": 5, "slow": 20}, **((config or {}).get("fw_regime") or {})}}
    data = {"BTC/USDT:USDT": daily(np.r_[np.full(100, 100.0), btc] if btc is not None else FLAT),
            **(members or {})}
    calls = []

    def get(p, tf):
        calls.append(p)
        return data.get(p, pd.DataFrame()).copy()
    s.dp = SimpleNamespace(get_pair_dataframe=get, get_analyzed_dataframe=lambda p, tf: (pd.DataFrame(), None),
                           runmode=SimpleNamespace(value="backtest"), current_whitelist=lambda: sorted(data))
    s._calls = calls
    return s


def hourly(start, hours):
    return pd.DataFrame({"date": pd.date_range(start, periods=hours, freq="1h", tz="UTC"), "close": [100.0] * hours,
                         "enter_long": [1] * hours, "enter_short": [0] * hours, "fw_stop": [99.0] * hours})


def lagging_members():
    return {f"X{i}/USDT:USDT": daily(np.r_[np.full(100, 100.0), DOWN]) for i in range(5)}


def test_column_recorded_and_regime_untouched_by_default():
    s = strat(members=lagging_members())
    out = s.advise_entry(hourly("2025-05-10", 3), {"pair": "X0/USDT:USDT"})
    assert (out["regime_breadth"] == -1.0).all()                     # 6 个里 5 个落后（BTC 自己领先）
    assert all(F.decode_plan(t)["breadth"] == "broad_down" for t in out["enter_tag"])
    assert out["enter_long"].sum() == 3


def test_combine_turns_up_into_range_and_slots_follow():
    cfg = {"fw_regime": {"breadth": {"combine": True}, "slots": {"up": "trend", "down": "trend", "range": None}}}
    s = strat(cfg, members=lagging_members())
    s.regime_slot = "trend"
    plain = strat({"fw_regime": {"slots": cfg["fw_regime"]["slots"]}}, members=lagging_members())
    plain.regime_slot = "trend"
    a = plain.advise_entry(hourly("2025-05-10", 3), {"pair": "X0/USDT:USDT"})
    b = s.advise_entry(hourly("2025-05-10", 3), {"pair": "X0/USDT:USDT"})
    assert (a["regime"] == RG.UP).all() and a["enter_long"].sum() == 3
    assert (b["regime"] == RG.RANGE).all() and b["enter_long"].sum() == 0     # 震荡槽位空置 → 不开新仓


def test_breadth_cached_per_day():
    s = strat(members=lagging_members())
    s.advise_entry(hourly("2025-05-10", 3), {"pair": "X0/USDT:USDT"})
    n = len(s._calls)
    s.advise_entry(hourly("2025-05-10", 3), {"pair": "X1/USDT:USDT"})
    assert len(s._calls) - n < 6                                     # 同一天第二个交易对不再取全类别日线


def test_review_and_matrix_by_breadth():
    tags = ["fw|s=98|c=|t=1|g=u|b=u|u=x", "fw|s=98|c=|t=1|g=u|b=m|u=x", "fw|s=98|c=|t=1|g=u|u=x"]
    trades = [{"trade_id": i, "pair": "ETH/USDT:USDT", "profit_abs": p, "enter_tag": t, "is_short": False,
               "close_date": f"2025-01-0{i + 1}"} for i, (t, p) in enumerate(zip(tags, [5.0, -2.0, 1.0]))]
    rows_ = RM.from_freqtrade(trades)
    assert [r["breadth"] for r in rows_] == ["广度向上", "广度分化", "未记录"]
    m = RM.compute(rows_)
    assert set(m["by_breadth"]) == {"广度向上·long", "广度分化·long", "未记录·long"}
    assert "开仓时市场广度·方向" in RM.to_markdown(m, "t")
    tf = pd.DataFrame([("u", False, 1.0, 1.0), ("d", True, -1.0, -1.0), ("", False, 0.5, None)],
                      columns=["breadth", "is_short", "pnl", "R"])
    assert set(matrix.regime_breakdown(tf, "breadth")) == {"broad_up·long", "broad_down·short", "unrecorded·long"}
