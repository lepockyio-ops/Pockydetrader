"""v2.21：外部审计修正（H1 重启后暂停、H2 价格夹取、H3 交易所止损单缺失、M3 总开关、Low）与记录（版本、计划、执行质量）。"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "monitor"))
import framework_base as F  # noqa: E402
import fw_ops as O  # noqa: E402
from alerts_core import SEV_CRIT, SEV_WARN, AlertConfig, AlertEngine  # noqa: E402
from test_framework_guarantees import NOW, FakeTrade, strat, tag  # noqa: E402


# ------------------------------------------------------------------ H1：重启后暂停，不是 STOPPED
def test_production_configs_start_paused():
    for f in ("user_data/config.json", "deploy/ft-api.json"):
        assert json.loads((ROOT / f).read_text("utf-8"))["initial_state"] == "paused", f
    for f in ROOT.glob("user_data/config-*.json"):                         # 模拟 / 官方模拟盘：running（自动恢复，测试环境）
        c = json.loads(f.read_text("utf-8"))
        if "fw_asset_classes" in c:
            assert c["initial_state"] in ("running", "paused"), f.name


def engine():
    return AlertEngine(AlertConfig(), clock=lambda: 1000.0)


def test_monitor_alerts_when_stopped():
    e = engine()
    a = e.check_bot_state("stopped", 2, 1000.0)
    assert a and a[0].rule == "bot_stopped" and a[0].severity == SEV_CRIT
    assert engine().check_bot_state("stopped", 0, 1000.0)[0].severity == SEV_WARN
    assert engine().check_bot_state("paused", 2, 1000.0) == [] and engine().check_bot_state("running", 2, 1000.0) == []


def test_monitor_alerts_when_news_guard_stale():
    e = engine()
    assert e.check_news_guard("/x/news.json", 1000.0 - 60, 1000.0) == []
    assert engine().check_news_guard("/x/news.json", 1000.0 - 3600, 1000.0)[0].rule == "news_guard_stale"
    assert engine().check_news_guard("/x/news.json", None, 1000.0)[0].severity == SEV_WARN
    assert engine().check_news_guard("", None, 1000.0) == []


# ------------------------------------------------------------------ H2：价格夹取越过计划边界
def ctag(stop, cap=None, entry=None, mode=None):
    return F.encode_plan(stop, cap, NOW - timedelta(minutes=15), "", entry, mode)


@pytest.mark.parametrize("side,stop,cap,rate,ok", [
    ("long", 98.0, 100.1, 100.0, True),
    ("long", 98.0, 100.1, 100.1 * 1.0004, True),          # 取整容差内
    ("long", 98.0, 100.1, 102.0, False),                  # freqtrade 把价格夹到对手价 × 0.98，越过了上限
    ("short", 102.0, 99.9, 100.0, True),
    ("short", 102.0, 99.9, 98.0, False),
])
def test_order_price_beyond_cap_is_rejected(side, stop, cap, rate, ok):
    s = strat(config={"fw_entry": {"mode": "taker"}})
    assert s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, rate, "GTC", NOW, ctag(stop, cap), side) is ok


def test_limit_entry_bound_is_checked():
    s = strat(config={"fw_entry": {"mode": "limit"}, "unfilledtimeout": {"entry": 60}})
    assert s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 99.0, "GTC", NOW, ctag(97.0, entry=99.0), "long")
    assert not s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 99.5, "GTC", NOW, ctag(97.0, entry=99.0), "long")


def test_shipped_configs_widen_price_clamp():
    for f in ROOT.glob("user_data/config*.json"):
        c = json.loads(f.read_text("utf-8"))
        if "fw_asset_classes" in c:
            assert c["custom_price_max_distance_ratio"] >= 0.05, f.name


# ------------------------------------------------------------------ H3：交易所止损单缺失
def live(s, sl_orders):
    s.config["dry_run"] = False
    s.order_types = {"stoploss_on_exchange": True}
    t = FakeTrade(tag(98.0), 100.0, 1.0)
    t.cd["stop_px"] = 98.0
    t.stop_loss = 98.0                                      # 引擎内存里的止损已经是框架止损
    t.is_short = False
    t.has_open_position = True
    t.open_sl_orders = sl_orders
    return t


def test_stop_not_adopted_without_exchange_order():
    s = strat()
    t = live(s, [])
    assert not s._stop_adopted(t, 98.0)
    assert s._stop_crossed(t, 98.0, 97.5)                  # 价格穿过 → custom_exit 市价离场
    t.open_sl_orders = [object()]
    assert s._stop_adopted(t, 98.0) and not s._stop_crossed(t, 98.0, 97.5)


def test_dry_run_unchanged():
    s = strat(config={"dry_run": True})
    s.order_types = {"stoploss_on_exchange": True}
    t = FakeTrade(tag(98.0), 100.0, 1.0)
    t.stop_loss, t.is_short, t.open_sl_orders = 98.0, False, []
    assert s._stop_adopted(t, 98.0)                         # dry-run 下 freqtrade 自己会做本地止损检查


def test_missing_exchange_stop_exits_after_grace():
    s = strat()
    t = live(s, [])
    assert s.custom_exit(t.pair, t, NOW, 99.0, 0.0) is None                 # 第一次发现：开始计时
    assert t.cd["sl_missing_since"]
    assert s.custom_exit(t.pair, t, NOW + timedelta(seconds=30), 99.0, 0.0) is None
    assert s.custom_exit(t.pair, t, NOW + timedelta(seconds=61), 99.0, 0.0) == "fw_no_exchange_stop"
    t2 = live(s, [])
    s.custom_exit(t2.pair, t2, NOW, 99.0, 0.0)
    t2.open_sl_orders = [object()]                                          # 补挂上了：清除计时
    assert s.custom_exit(t2.pair, t2, NOW + timedelta(seconds=120), 99.0, 0.0) is None and not t2.cd["sl_missing_since"]
    assert F.is_stop_exit("fw_no_exchange_stop")


# ------------------------------------------------------------------ M3：总开关（可选）
def test_kill_settings_and_state_machine():
    assert O.kill_settings({})["enabled"] is False
    with pytest.raises(ValueError):
        O.kill_settings({"fw_kill_switch": {"enabled": True, "daily_dd_pct": 0}})
    with pytest.raises(ValueError):
        O.kill_settings({"fw_kill_switch": {"foo": 1}})
    st, fired = O.update_kill_state({}, 10_000, NOW, 3.0)
    assert not fired and st["start_equity"] == 10_000
    st, fired = O.update_kill_state(st, 9_750, NOW + timedelta(hours=1), 3.0)
    assert not fired
    st, fired = O.update_kill_state(st, 9_690, NOW + timedelta(hours=2), 3.0)
    assert fired and st["killed"]
    st2, fired2 = O.update_kill_state(st, 10_500, NOW + timedelta(days=1), 3.0)   # 触发后不会自动解除
    assert st2["killed"] and not fired2
    st, _ = O.update_kill_state({"day": "2000-01-01", "start_equity": 5}, 10_000, NOW, 3.0)    # 新的一天重设起点
    assert st["start_equity"] == 10_000


def test_kill_switch_flattens_and_blocks(tmp_path):
    cfg = {"user_data_dir": str(tmp_path), "fw_kill_switch": {"enabled": True, "daily_dd_pct": 3.0}}
    s = strat(config=cfg)
    s.bot_start()
    t = FakeTrade(tag(98.0), 100.0, 1.0)
    t.cd["stop_px"] = 98.0
    assert s.custom_exit(t.pair, t, NOW, 99.0, 0.0) is None
    (tmp_path / "fw_kill.json").write_text(json.dumps({"killed": True, "reason": "测试"}), "utf-8")
    assert s.custom_exit(t.pair, t, NOW, 99.0, 0.0) == "fw_kill"
    assert not s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, tag(98.0), "long")
    s.dp.runmode = SimpleNamespace(value="backtest")                         # 回测不用总开关
    assert s.custom_exit(t.pair, t, NOW, 99.0, 0.0) is None


def test_kill_switch_loop_writes_state(tmp_path, monkeypatch):
    cfg = {"user_data_dir": str(tmp_path), "fw_kill_switch": {"enabled": True, "daily_dd_pct": 3.0}}
    s = strat(config=cfg)
    eq = iter([10_000.0, 9_600.0])
    monkeypatch.setattr(s, "_equity_with_upnl", lambda: next(eq))
    s.bot_loop_start(NOW)
    assert not json.loads((tmp_path / "fw_kill.json").read_text("utf-8")).get("killed")
    s.bot_loop_start(NOW + timedelta(minutes=5))
    st = json.loads((tmp_path / "fw_kill.json").read_text("utf-8"))
    assert st["killed"] and "4.00%" in st["reason"]


def test_kill_switch_disabled_by_default(tmp_path):
    s = strat(config={"user_data_dir": str(tmp_path)})
    s.bot_loop_start(NOW)
    assert not (tmp_path / "fw_kill.json").exists()


# ------------------------------------------------------------------ 版本、计划、执行质量（建议 #7 / #2 / #6 轻量版）
def test_version_snapshot_hashes_and_scrubs():
    s = strat(config={"exchange": {"name": "binance", "key": "K", "secret": "S", "pair_whitelist": ["A"]}, "dry_run": True})
    snap = s.version_info(refresh=True)
    assert snap["code"]["framework_base.py"] and len(snap["params_hash"]) == 64
    text = json.dumps(snap["params"])
    assert '"K"' not in text and '"S"' not in text and "pair_whitelist_hash" in text
    s2 = strat(config={"exchange": {"name": "binance"}, "dry_run": True}, params={"risk_per_trade": 0.003})
    assert s2.version_info(refresh=True)["params_hash"] != snap["params_hash"]    # 参数不同，哈希不同


def test_bind_writes_version_and_plan():
    s = strat()
    t = FakeTrade(tag(98.0, cap=100.1), 100.0, 1.0)
    assert s._bind_stop(t) == 98.0
    v = json.loads(t.cd["fw_version"]); p = json.loads(t.cd["fw_plan"])
    assert len(v["params_hash"]) == 12 and p["plan"]["stop"] == 98.0 and p["plan"]["cap"] == 100.1
    assert p["risk"]["risk_per_trade"] == F.FW_DEFAULTS["risk_per_trade"] and p["entry_mode"] == "taker"


def test_execution_records(tmp_path, monkeypatch):
    log = tmp_path / "exec.jsonl"
    monkeypatch.setenv("S03_EXEC_LOG", str(log))
    import pandas as pd

    s = strat(signal_rows=[{"date": pd.Timestamp(NOW - timedelta(minutes=15)), "close": 100.0}])
    t = FakeTrade(tag(98.0), 100.05, 1.0)
    t.entry_side, t.exit_side, t.is_short, t.id, t.exit_reason = "buy", "sell", False, 7, None
    entry = SimpleNamespace(ft_order_side="buy", order_type="limit", ft_price=100.1, price=100.1, safe_price=100.05,
                            average=100.05, stop_price=None, filled=1.0, order_date_utc=NOW, order_filled_utc=NOW)
    s.order_filled(t.pair, t, entry, NOW)
    e = json.loads(t.cd["exec_entry"])
    assert e["signal_close"] == 100.0 and abs(e["slip_vs_signal_pct"] - 0.05) < 1e-6 and e["slip_vs_order_pct"] < 0
    t.exit_reason = "stoploss_on_exchange"
    stop = SimpleNamespace(ft_order_side="stoploss", order_type="stop_market", ft_price=98.0, price=98.0, safe_price=97.8,
                           average=97.8, stop_price=98.0, filled=1.0, order_date_utc=NOW, order_filled_utc=NOW)
    s.order_filled(t.pair, t, stop, NOW)
    x = json.loads(t.cd["exec_exit"])
    assert abs(x["slip_vs_stop_pct"] - (98.0 - 97.8) / 98.0 * 100) < 1e-4
    lines = [json.loads(l) for l in log.read_text("utf-8").splitlines()]
    assert [r["kind"] for r in lines] == ["entry", "exit"]


@pytest.mark.parametrize("short,ref,fill,closing,want", [
    (False, 100, 101, False, 1.0), (False, 100, 99, True, 1.0), (True, 100, 99, False, 1.0), (True, 100, 101, True, 1.0),
    (False, 100, 99, False, -1.0)])
def test_adverse_pct(short, ref, fill, closing, want):
    assert O.adverse_pct(short, ref, fill, closing) == want
