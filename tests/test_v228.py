"""v2.28：所有配置默认全市场 + 流动性过滤；按资产类别的最大持仓数（crypto 5、us_equity 5，用户可改）；动态列表的固定列表与研究附加。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))
import framework_base as F  # noqa: E402
from test_framework_guarantees import NOW, FakeTrade, strat, tag  # noqa: E402

CONFIGS = [f for f in sorted(ROOT.glob("user_data/config*.json")) if "private" not in f.name]


@pytest.mark.parametrize("f", CONFIGS, ids=lambda f: f.name)
def test_every_config_is_dynamic_full_market(f):
    c = json.loads(f.read_text("utf-8"))
    names = [p["method"] for p in c["pairlists"]]
    assert names[0] == "VolumePairList" and c["exchange"]["pair_whitelist"] == []
    if "testnet" not in f.name:                           # 测试网的成交量是模拟的：流动性过滤由 s03ft testnet pairs 体检完成
        assert c["pairlists"][0].get("min_value") and "AgeFilter" in names
    ue = c["fw_asset_classes"]["us_equity"]
    assert ue["auto_tradfi"] is True and ue["exclude_defaults"] is True
    assert c["fw_limits"]["max_positions"] == {"crypto": 5, "us_equity": 5}


def eq_strat(params=None, open_trades=(), config=None):
    s = strat(params, open_trades=open_trades, config=config)
    s.asset_class = lambda p: "us_equity" if p and p.startswith(("TSLA", "NVDA", "AAPL", "MSFT", "AMZN", "META")) else None
    return s


def trades(pairs):
    return [FakeTrade(tag(99.0), 100.0, 0.001, pair=p) for p in pairs]


@pytest.mark.real_defaults
def test_default_limits_are_five_and_five():
    assert F.FW_DEFAULTS["max_positions"] == {"crypto": 5, "us_equity": 5}


def test_per_class_position_limit():
    lim = {"max_positions": {"crypto": 5, "us_equity": 5}}
    five_crypto = trades(["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT", "BNB/USDT:USDT", "HYPE/USDT:USDT"])
    s = eq_strat(lim, open_trades=five_crypto)
    assert "crypto 已有 5 笔" in s._max_positions_reason("DOGE/USDT:USDT", five_crypto)
    assert s._max_positions_reason("TSLA/USDT:USDT", five_crypto) is None           # 股票另算
    four_eq = trades(["TSLA/USDT:USDT", "NVDA/USDT:USDT", "AAPL/USDT:USDT", "MSFT/USDT:USDT"])
    assert eq_strat(lim)._max_positions_reason("AMZN/USDT:USDT", four_eq) is None
    assert "us_equity" in eq_strat(lim)._max_positions_reason("META/USDT:USDT", four_eq + trades(["AMZN/USDT:USDT"]))


@pytest.mark.real_defaults
def test_confirm_entry_enforces_limit_and_config_overrides(caplog):
    five = trades(["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT", "BNB/USDT:USDT", "HYPE/USDT:USDT"])
    s = eq_strat({"risk_per_trade": 0.005, "max_open_risk": 0.9}, open_trades=five)
    caplog.set_level("INFO")
    assert s.confirm_trade_entry("DOGE/USDT:USDT", "limit", 0.001, 100.0, "GTC", NOW, tag(99.0), "long") is False
    assert "持仓数上限" in caplog.text
    s.config = {"fw_limits": {"max_positions": {"crypto": 8}}}                     # 你改了 crypto；us_equity 沿用 5
    assert s.fw["max_positions"] == {"crypto": 8, "us_equity": 5}
    assert s._max_positions_reason("DOGE/USDT:USDT", five) is None
    s.config = {"fw_limits": {"max_positions": {"crypto": None}}}                  # null = 不限
    assert s._max_positions_reason("DOGE/USDT:USDT", five * 3) is None


def test_limits_validation():
    base = {**F.FW_DEFAULTS, "risk_per_trade": 0.004, "max_open_risk": 0.02}
    assert F.limits_problems({**base, "max_positions": {"crypto": 5, "us_equity": None}}) == []
    assert F.limits_problems({**base, "max_positions": {"crypto": -1}}) != []
    assert F.limits_problems({**base, "max_positions": {"crypto": 2.5}}) != []
    assert F.limits_problems({**base, "max_positions": 5}) != []


def test_research_requires_frozen_pairs_for_dynamic_config(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "research"))
    import matrix
    monkeypatch.delenv("S03_PAIRS_OVERLAY", raising=False)
    monkeypatch.chdir(tmp_path)
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"pairlists": [{"method": "VolumePairList"}], "exchange": {"pair_whitelist": []}}), "utf-8")
    monkeypatch.setattr(matrix, "CONFIG", str(cfg))
    with pytest.raises(SystemExit, match="pairs freeze"):
        matrix.config_args()
    from s03ft import pairs as P
    ov = P.write(tmp_path, cfg, ["BTC/USDT:USDT"])
    assert json.loads(ov.read_text("utf-8"))["pairlists"] == [{"method": "StaticPairList"}]
    assert matrix.config_args()[:4] == ["-c", str(cfg), "-c", str(Path("user_data/pairs") / "cfg.static.json")]
    cfg.write_text(json.dumps({"pairlists": [{"method": "StaticPairList"}], "exchange": {"pair_whitelist": ["X"]}}), "utf-8")
    assert matrix.config_args()[:2] == ["-c", str(cfg)] and len(matrix.config_args()) in (2, 4)
