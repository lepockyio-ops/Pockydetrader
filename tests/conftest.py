"""测试共用设置（v2.23）：框架的单笔风险、总在险风险、相关性、最长持仓不再有默认值。
单元测试仍按 v2.22 以前的示例值运行（TEST_LIMITS，只用于测试），以保持原有护栏测试不变；
标了 @pytest.mark.real_defaults 的测试使用真实的“没有默认值”状态。真实 freqtrade 回测用 tests/limits-test.json。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
TEST_LIMITS = {"risk_per_trade": 0.005, "max_open_risk": 0.015, "corr_threshold": 0.8, "max_hold_days": 30,
               "max_positions": {"crypto": None, "us_equity": None},       # 原有护栏测试不受持仓数上限与净敞口影响
               "max_net_exposure_r": None}
LIMITS_FILE = ROOT / "tests" / "limits-test.json"


def pytest_configure(config):
    config.addinivalue_line("markers", "real_defaults: 不注入测试用风险限制，检查 v2.23 的真实默认值")


@pytest.fixture(autouse=True)
def _test_limits(request, monkeypatch):
    monkeypatch.delenv("S03_EQUITY_EVENTS_FILE", raising=False)    # v2.30：个股事件文件只用测试里显式给的
    if request.node.get_closest_marker("real_defaults"):
        yield
        return
    import framework_base as F
    for k, v in TEST_LIMITS.items():
        monkeypatch.setitem(F.FW_DEFAULTS, k, v)
    if "S03_PAIRS_OVERLAY" not in __import__("os").environ:       # 配置默认是动态列表：研究矩阵测试用固定的 5 个交易对
        monkeypatch.setenv("S03_PAIRS_OVERLAY", str(ROOT / "tests" / "pairs-okx5.json"))
    yield
