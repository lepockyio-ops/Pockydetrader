"""v2.24：MartinLukPullback 的默认风险配置（按用户设定的 15% 最大回撤与回测推导）与弹性风险（按已实现回撤缩放）。"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
import framework_base as F  # noqa: E402
import fw_ops as O  # noqa: E402
from test_framework_guarantees import NOW, strat, tag  # noqa: E402


@pytest.mark.real_defaults
def test_martinluk_defaults_satisfy_limits_and_config_overrides():
    import MartinLukPullback as M
    s = M.MartinLukPullback.__new__(M.MartinLukPullback)
    s.config = {"fw_limits": {"risk_per_trade": None, "max_open_risk": None}}
    assert s.fw["risk_per_trade"] == 0.00406 and s.fw["max_open_risk"] == 0.0203 and F.limits_problems(s.fw) == []
    assert "corr_threshold" not in s.fw and s.fw["max_hold_days"] is None            # v2.45 删除相关性限制；最长持仓默认关闭
    s.config = {"fw_limits": {"risk_per_trade": 0.002, "max_open_risk": 0.01}}
    assert s.fw["risk_per_trade"] == 0.002                                           # 你填的值优先
    rs = s.scaling_settings()
    assert rs["enabled"] and rs["max_dd_pct"] == 15
    s.config = {"fw_risk_scaling": {"enabled": False}}
    assert not s.scaling_settings()["enabled"]
    assert abs(0.15 / 36.95 - 0.00406) < 5e-6 and abs(0.00406 * 5 - 0.0203) < 1e-9     # 推导口径


def test_scale_settings_validation():
    assert O.scale_settings(None)["enabled"] is False
    with pytest.raises(ValueError):
        O.scale_settings({"enabled": True})                                          # 没有最大回撤
    with pytest.raises(ValueError):
        O.scale_settings({"enabled": True, "max_dd_pct": 15, "tiers": [[0.5, 0.5], [0.3, 0.25]]})
    with pytest.raises(ValueError):
        O.scale_settings({"enabled": True, "max_dd_pct": 15, "tiers": [[0.3, 0.5], [0.5, 0.75]]})
    with pytest.raises(ValueError):
        O.scale_settings({"bogus": 1})


def test_realized_drawdown_and_factor():
    closed = [(1, 100.0), (2, -300.0), (3, -200.0)]                                  # 起点 10_400 → 最高 10_500 → 现在 10_000
    dd = O.realized_drawdown_pct(closed, 10_000.0)
    assert dd == pytest.approx(500 / 10_500 * 100)
    st = O.scale_settings({"enabled": True, "max_dd_pct": 15})
    assert O.scale_factor(0.0, st) == 1.0
    assert O.scale_factor(5.0, st) == 0.75 and O.scale_factor(7.5, st) == 0.5 and O.scale_factor(10.05, st) == 0.25
    assert O.scale_factor(50, O.scale_settings(None)) == 1.0
    assert O.realized_drawdown_pct([], 10_000.0) == 0.0


def closed_trade(p, days):
    return SimpleNamespace(close_date_utc=NOW - timedelta(days=days), close_profit_abs=p)


def test_stake_and_open_risk_scale_with_drawdown():
    base = strat()
    st0 = base.custom_stake_amount("BTC/USDT:USDT", NOW, 100.0, 0, 0, 1e9, 10, tag(98.0), "long")
    s = strat(closed_trades=[closed_trade(500.0, 5), closed_trade(-1300.0, 2)])       # 已实现回撤约 11.5%（超过 15% 的 67%）
    s.risk_scaling = {"enabled": True, "max_dd_pct": 15}
    f, dd = s.risk_scale(NOW)
    assert f == 0.25 and dd > 10
    st1 = s.custom_stake_amount("BTC/USDT:USDT", NOW, 100.0, 0, 0, 1e9, 10, tag(98.0), "long")
    assert st1 == pytest.approx(st0 * 0.25)
    s.risk_scaling = {"enabled": True, "max_dd_pct": 15, "lookback_days": 1}          # 回看 1 天：两笔都在窗口外
    assert s.risk_scale(NOW)[0] == 1.0


def test_measure_overlay_turns_scaling_off():
    import json
    c = json.loads((ROOT / "research" / "limits-measure.json").read_text("utf-8"))
    assert c["fw_risk_scaling"]["enabled"] is False
