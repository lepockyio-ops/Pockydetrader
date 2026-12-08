"""v2.23：MartinLukPullback 为默认策略；单笔风险、总在险风险没有默认值（必须由你设定）；最大持仓数、相关性、最长持仓默认关闭；
按回测推导交易限制（fwresearch limits）。"""
from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))
import framework_base as F  # noqa: E402
import fw_assets as A  # noqa: E402
from test_framework_guarantees import NOW, FakeTrade, strat, tag  # noqa: E402

CONFIGS = [f for f in sorted(ROOT.glob("user_data/config*.json")) if "private" not in f.name]


@pytest.mark.parametrize("f", CONFIGS, ids=lambda f: f.name)
def test_configs_default_strategy_and_limits(f):
    c = json.loads(f.read_text("utf-8"))
    assert c["strategy"] == "MartinLukPullback" and c["max_open_trades"] == -1
    assert isinstance(c["stake_amount"], (int, float))                      # freqtrade：持仓数不限时 stake_amount 不能也是 unlimited
    lim = c["fw_limits"]
    assert all(lim[k] is None for k in F.LIMIT_KEYS if k not in ("max_positions", "max_net_exposure_r"))  # 没有替你填数值
    assert lim["max_positions"] == {"crypto": 5, "us_equity": 5}             # 用户设定（v2.28）


@pytest.mark.real_defaults
def test_no_builtin_defaults():
    assert all(F.FW_DEFAULTS[k] is None for k in F.LIMIT_KEYS if k not in ("max_positions", "max_net_exposure_r"))
    probs = F.limits_problems(F.FW_DEFAULTS)
    assert len(probs) == 2 and "risk_per_trade" in probs[0] and "max_open_risk" in probs[1]
    with pytest.raises(ValueError):
        F.stake_for(10_000, 0.01, 5, F.FW_DEFAULTS)


@pytest.mark.real_defaults
def test_entry_rejected_until_user_sets_limits():
    s = strat(params={"risk_per_trade": None, "max_open_risk": None})
    s.framework_params = {"event_file_required": False}
    assert s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, tag(99.0), "long") is False
    s.config = {"fw_limits": {"risk_per_trade": 0.004, "max_open_risk": 0.02}}
    assert s.fw["risk_per_trade"] == 0.004 and F.limits_problems(s.fw) == []


@pytest.mark.real_defaults
def test_bot_start_refuses_without_limits():
    s = strat()
    s.framework_params = {"event_file_required": False}
    with pytest.raises(ValueError, match="风险限制"):
        s.bot_start()


def test_config_limits_validation_and_priority():
    assert F.config_limits({"fw_limits": {"risk_per_trade": None, "_说明": "x"}}) == {}
    with pytest.raises(ValueError):
        F.config_limits({"fw_limits": {"bogus": 3}})
    s = strat(params={"risk_per_trade": 0.003}, config={"fw_limits": {"risk_per_trade": 0.002}})
    assert s.fw["risk_per_trade"] == 0.002                                      # 配置（你设定）优先于策略
    bad = {**F.FW_DEFAULTS, "risk_per_trade": 0.02, "max_open_risk": 0.01}
    assert any("小于" in p for p in F.limits_problems(bad))
    assert F.limits_problems({**F.FW_DEFAULTS, "risk_per_trade": 1.5}) != []
    assert F.limits_problems({**F.FW_DEFAULTS, "corr_threshold": 0}) != []
    assert F.limits_problems({**F.FW_DEFAULTS, "max_hold_days": -1}) != []


def test_correlation_and_max_hold_off_when_null():
    s = strat(params={"corr_threshold": None, "max_hold_days": None})
    assert s._corr_ok("BTC/USDT:USDT", [FakeTrade(tag(99.0), 100.0, 1.0, pair="ETH/USDT:USDT")]) is True
    t = FakeTrade(tag(99.0), 100.0, 1.0)
    t.open_date_utc = NOW - timedelta(days=400)
    t.is_short = False
    t.get_custom_data = lambda k: None
    assert s.custom_exit("BTC/USDT:USDT", t, NOW, 100.0, 0.0) != "max_hold"


def test_asset_class_params_apply_when_framework_unset():
    base = {**F.FW_DEFAULTS, "max_hold_days": None, "stop_min_pct": 0.8, "stop_max_pct": 3.0}
    assert A.merge_params(base, {"max_hold_days": 5}, "x")["max_hold_days"] == 5.0


def test_martinluk_is_default_and_dynamic_whitelist():
    import MartinLukPullback as M
    s = M.MartinLukPullback.__new__(M.MartinLukPullback)
    s.config = {"exchange": {"pair_whitelist": ["BTC/USDT:USDT"]}}
    assert s._pair_enabled("BTC/USDT:USDT") and not s._pair_enabled("SOL/USDT:USDT")
    s.config = {"exchange": {"pair_whitelist": []}}                             # 全市场配置
    assert s._pair_enabled("SOL/USDT:USDT")
    sys.path.insert(0, str(ROOT / "research"))
    import matrix
    assert matrix.strategy_name() in ("MartinLukPullback",) or "FW_STRATEGY" in __import__("os").environ


def test_limits_tool_analysis():
    from fwresearch import limits as L
    t0 = pd.Timestamp("2026-10-01", tz="UTC")
    rows = []
    for i, p in enumerate([10, -10, -10, -10, 30, -10]):                      # 每笔风险 10（R = ±1、3）
        rows.append({"pair": "BTC/USDT:USDT", "open_date": t0 + pd.Timedelta(hours=i * 10),
                     "close_date": t0 + pd.Timedelta(hours=i * 10 + (30 if i == 0 else 5)), "amount": 10.0, "open_rate": 100.0,
                     "enter_tag": F.encode_plan(99.0, None, t0), "profit_abs": p, "leverage": 5.0})
    r = L.analyze(pd.DataFrame(rows), 10_000, None)
    # 按平仓时间：-1 -1 +1 -1 +3 -1 → 最大回撤 2R、最长连亏 2；第 0 笔持仓 30 小时，与第 1、2 笔重叠 → 峰值 2 笔
    assert r["max_drawdown_R"] == 2.0 and r["max_losing_streak"] == 2 and r["peak_concurrent_positions"] == 2
    assert r["candidate_fw_limits"]["risk_per_trade"] is None and r["candidate_fw_limits"]["max_hold_days"] == 2
    r2 = L.analyze(pd.DataFrame(rows), 10_000, 6.0)
    assert r2["candidate_fw_limits"]["risk_per_trade"] == pytest.approx(0.03) and r2["candidate_fw_limits"]["max_open_risk"] == pytest.approx(0.06)
    assert any("样本少" in n for n in r2["notes"])


def test_measure_overlay_is_marked_not_for_trading():
    c = json.loads((ROOT / "research" / "limits-measure.json").read_text("utf-8"))
    assert "不是建议值" in c["_说明"] and c["fw_limits"]["max_hold_days"] is None
