"""入场下单方式（v2.19）：taker / maker / limit 的价格、撤单规则、设置校验、研究压力方案。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))
import framework_base as F  # noqa: E402
import fw_entry as E  # noqa: E402
from test_framework_guarantees import NOW, FakeTrade, strat  # noqa: E402

UT = {"entry": 60, "exit": 10, "unit": "minutes"}


def cfg(mode="limit", **kw):
    return {"fw_entry": {"mode": mode, **kw}, "unfilledtimeout": dict(UT)}


def tag(stop, cap=None, entry=None, user=""):
    return F.encode_plan(stop, cap, NOW - timedelta(minutes=15), user, entry)


# ------------------------------------------------------------------ 设置
@pytest.mark.parametrize("raw,msg", [({"mode": "post"}, "mode"), ({"foo": 1}, "未知字段"), ({"max_wait_min": 0}, "为正"),
                                     ({"limit_fallback": "x"}, "limit_fallback")])
def test_parse_errors(raw, msg):
    with pytest.raises(ValueError, match=msg):
        E.parse({"fw_entry": raw})


def test_default_is_auto():
    assert E.parse({})["mode"] == "auto" and E.config_problems({}) == []


@pytest.mark.parametrize("c,ok", [
    (cfg("limit", max_wait_min=60), True),
    (cfg("limit", max_wait_min=90), False),                                   # freqtrade 会先撤单
    ({**cfg("maker"), "unfilledtimeout": {"entry": 3600, "unit": "seconds"}}, True),
    ({**cfg("taker"), "order_time_in_force": {"entry": "PO"}}, False),         # taker + post-only
    ({**cfg("maker"), "order_time_in_force": {"entry": "PO"}, "exchange": {"name": "okx"}}, False),
    ({**cfg("maker"), "order_time_in_force": {"entry": "PO"}, "exchange": {"name": "bybit"}}, True),
    ({**cfg("auto"), "order_time_in_force": {"entry": "PO"}, "exchange": {"name": "bybit"}}, False),   # auto 里有直接成交单
    ({**cfg("auto"), "unfilledtimeout": {"entry": 3, "unit": "minutes"}}, False),                        # auto 要能挂满 max_wait
    ({**cfg("taker"), "unfilledtimeout": {"entry": 3, "unit": "minutes"}}, True),
])
def test_config_problems(c, ok):
    assert (E.config_problems(c) == []) is ok


def test_bot_start_and_confirm_reject_bad_settings():
    s = strat(config=cfg("limit", max_wait_min=90))
    with pytest.raises(ValueError, match="入场下单方式"):
        s.bot_start()
    bad = strat(config={"fw_entry": {"mode": "x"}})
    assert not bad.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, tag(98.0, entry=99.5), "long")


# ------------------------------------------------------------------ 计划里的挂单价
def test_plan_roundtrip_with_entry_and_pipe_in_user_tag():
    p = F.decode_plan(tag(98.0, 100.1, 99.5, user="a|b=c"))
    assert p["stop"] == 98.0 and p["cap"] == 100.1 and p["entry"] == 99.5 and p["user"] == "a|b=c"
    old = "fw|s=98|c=|t=1700000000|u=x|y"                                      # v2.18 及以前的标签
    p = F.decode_plan(old)
    assert p["entry"] is None and p["user"] == "x|y"


def test_advise_entry_writes_entry_price():
    import pandas as pd

    s = strat()
    df = pd.DataFrame({"date": pd.date_range("2026-10-01", periods=3, freq="15min", tz="UTC"), "close": [100.0] * 3,
                       "enter_long": [0, 1, 0], "fw_stop": [98.0] * 3, "fw_entry_price": [99.0, 99.5, 99.0]})
    s.populate_entry_trend = lambda d, m: d
    out = s.advise_entry(df, {"pair": "BTC/USDT:USDT"})
    assert F.decode_plan(out["enter_tag"][1])["entry"] == 99.5


# ------------------------------------------------------------------ 挂单价格
@pytest.mark.parametrize("mode,side,best,limit,cap,want", [
    ("taker", "long", 99.9, 99.0, None, 100.0),
    ("maker", "long", 99.9, None, None, 99.9),         # 买一
    ("maker", "short", 100.1, None, None, 100.1),      # 卖一
    ("maker", "long", None, None, None, 100.0),        # 拿不到订单簿（回测）：用 freqtrade 的价格
    ("limit", "long", None, 99.0, None, 99.0),
    ("limit", "long", None, 101.0, None, 100.0),       # 挂单价比对手价差：按对手价（直接成交）
    ("limit", "short", None, 101.0, None, 101.0),
    ("limit", "short", None, 99.0, None, 100.0),
    ("maker", "long", 99.9, None, 99.5, 99.5),         # 不超过 fw_entry_cap
    ("limit", "long", None, None, None, None),         # 没有挂单价：skip
])
def test_order_price(mode, side, best, limit, cap, want):
    assert E.order_price(mode, side, 100.0, best, limit, cap) == want


def test_limit_fallback_taker():
    assert E.order_price("limit", "long", 100.0, None, None, None, "taker") == 100.0


def test_custom_entry_price_modes():
    s = strat(config=cfg("maker"))
    s.dp.orderbook = lambda p, n: {"bids": [[99.8, 1]], "asks": [[100.2, 1]]}
    assert s.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.2, tag(98.0), "long") == 99.8
    assert s.custom_entry_price("BTC/USDT:USDT", None, NOW, 99.8, tag(102.0), "short") == 100.2
    lim = strat(config=cfg("limit"))
    assert lim.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.2, tag(98.0, entry=99.0), "long") == 99.0
    tk = strat(config={})
    assert tk.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.2, tag(98.0, cap=100.1), "long") == 100.1


def test_research_penetration_only_in_backtest_and_only_for_resting_orders():
    s = strat(params={"research_limit_penetration_pct": 0.1}, config=cfg("limit"))
    assert s.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.0, tag(98.0, entry=99.0), "long") == 99.0     # dry-run：不挪
    s.dp.runmode = SimpleNamespace(value="backtest")
    assert abs(s.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.0, tag(98.0, entry=99.0), "long") - 99.0 * 0.999) < 1e-9
    assert abs(s.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.0, tag(102.0, entry=101.0), "short") - 101.0 * 1.001) < 1e-9
    t = strat(params={"research_limit_penetration_pct": 0.1}, config={})
    t.dp.runmode = SimpleNamespace(value="backtest")
    assert t.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.0, tag(98.0), "long") == 100.0             # taker 不受影响


def test_limit_skip_without_entry_price():
    s = strat(config=cfg("limit"))
    assert not s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, tag(98.0), "long")
    assert s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 99.0, "GTC", NOW, tag(98.0, entry=99.0), "long")
    f = strat(config=cfg("limit", limit_fallback="taker"))
    assert f.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, tag(98.0), "long")


def test_sizing_uses_order_price():
    """定仓按挂单价：同一个止损，挂得越低，止损距离越近，名义价值越大，但止损风险不变。"""
    s = strat(config=cfg("limit"))
    for px in (100.0, 99.0):
        lev = s.leverage("BTC/USDT:USDT", NOW, px, 10, 75, tag(97.5, entry=px), "long")
        stake = s.custom_stake_amount("BTC/USDT:USDT", NOW, px, 0, 0, 1e9, lev, tag(97.5, entry=px), "long")
        qty = stake * lev / px
        risk = qty * (px - 97.5)
        assert risk <= 10_000 * F.FW_DEFAULTS["risk_per_trade"] * 1.0001


# ------------------------------------------------------------------ 撤单规则
class Order(SimpleNamespace):
    pass


def pending(side="long", stop=98.0, entry=99.0, age_min=10, filled=0.0, pair="BTC/USDT:USDT"):
    t = FakeTrade(tag(stop, entry=entry), entry, 0.0, pair=pair)
    t.is_short = side == "short"
    t.open_rate_requested = entry
    o = Order(filled=filled, status="open", order_date_utc=NOW - timedelta(minutes=age_min))
    return t, o


def rows(close, enter_long=0, enter_short=0):
    return [{"date": NOW, "close": close, "enter_long": enter_long, "enter_short": enter_short}]


@pytest.mark.parametrize("kw,row,want", [
    ({}, rows(100.0), None),
    ({"age_min": 61}, rows(100.0), "max_wait"),
    ({}, rows(97.9), "stop_crossed_before_fill"),
    ({"side": "short", "stop": 102.0, "entry": 101.0}, rows(102.1), "stop_crossed_before_fill"),
    ({}, rows(100.0, enter_short=1), "opposite_signal"),
    ({"filled": 0.3}, rows(100.0), "partial"),
])
def test_pending_cancel_rules(kw, row, want):
    s = strat(config=cfg("limit", max_wait_min=60), signal_rows=row)
    t, o = pending(**kw)
    got = s.check_entry_timeout(t.pair, t, o, NOW)
    assert got is (want is not None)
    if want and want != "partial":
        assert t.cd["entry_cancel_reason"] == want


def test_taker_orders_cancel_after_taker_wait():
    """v2.20：直接成交单由框架按 taker_wait_min（3 分钟）撤单；不看止损穿越、反向信号（与以前一样）。"""
    s = strat(config=cfg("taker"), signal_rows=rows(97.0, enter_short=1))
    t, o = pending(age_min=2)
    assert s.check_entry_timeout(t.pair, t, o, NOW) is False
    t, o = pending(age_min=3)
    assert s.check_entry_timeout(t.pair, t, o, NOW) is True and t.cd["entry_cancel_reason"] == "taker_wait"


# ------------------------------------------------------------------ v2.20：auto（策略逐个信号选）
@pytest.mark.parametrize("mode,plan,want", [
    ("auto", {"mode": "maker"}, "maker"), ("auto", {"mode": "LIMIT", "entry": 99.0}, "limit"),
    ("auto", {"entry": 99.0}, "limit"), ("auto", {}, "taker"), ("auto", None, "taker"),
    ("auto", {"mode": "post"}, "post"),                                       # 无效值原样返回，入场检查拒绝
    ("taker", {"mode": "limit", "entry": 99.0}, "taker"),                     # 锁定模式忽略信号的选择
])
def test_effective_mode(mode, plan, want):
    assert E.effective_mode(E.parse({"fw_entry": {"mode": mode}}), plan) == want


def auto_tag(stop, entry=None, mode=None):
    return F.encode_plan(stop, None, NOW - timedelta(minutes=15), "", entry, mode)


def test_auto_prices_follow_signal_choice():
    s = strat(config=cfg("auto"))
    s.dp.orderbook = lambda p, n: {"bids": [[99.8, 1]], "asks": [[100.2, 1]]}
    assert s.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.2, auto_tag(98.0, mode="maker"), "long") == 99.8
    assert s.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.2, auto_tag(98.0, 99.0, "limit"), "long") == 99.0
    assert s.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.2, auto_tag(98.0, 99.0, "taker"), "long") == 100.2
    assert s.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.2, auto_tag(98.0, 99.0), "long") == 99.0      # 没写方式、有挂单价 → limit
    assert s.custom_entry_price("BTC/USDT:USDT", None, NOW, 100.2, auto_tag(98.0), "long") == 100.2           # 都没写 → taker


def test_auto_rejects_invalid_signal_mode_and_limit_without_price():
    s = strat(config=cfg("auto"))
    assert not s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, auto_tag(98.0, mode="post"), "long")
    assert not s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, auto_tag(98.0, mode="limit"), "long")
    assert not s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, auto_tag(98.0, mode="maker"), "long")  # v2.21：拿不到订单簿
    s.dp.orderbook = lambda p, n: {"bids": [[99.9, 1]], "asks": [[100.1, 1]]}
    assert s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 99.9, "GTC", NOW, auto_tag(98.0, mode="maker"), "long")


def test_auto_cancel_rules_follow_each_order():
    s = strat(config=cfg("auto"), signal_rows=rows(100.0))
    t, o = pending(age_min=5)
    t.enter_tag = auto_tag(98.0, mode="taker")
    assert s.check_entry_timeout(t.pair, t, o, NOW) is True and t.cd["entry_cancel_reason"] == "taker_wait"
    t, o = pending(age_min=5)
    t.enter_tag = auto_tag(98.0, 99.0, "limit")
    assert s.check_entry_timeout(t.pair, t, o, NOW) is False                  # 挂单：60 分钟内保留


def test_advise_entry_writes_signal_mode():
    import pandas as pd

    s = strat()
    df = pd.DataFrame({"date": pd.date_range("2026-10-01", periods=2, freq="15min", tz="UTC"), "close": [100.0] * 2,
                       "enter_long": [1, 1], "fw_stop": [98.0] * 2, "fw_entry_mode": ["maker", None]})
    out = s.advise_entry(df, {"pair": "BTC/USDT:USDT"})
    assert F.decode_plan(out["enter_tag"][0])["mode"] == "maker" and F.decode_plan(out["enter_tag"][1])["mode"] is None


def test_gate_cancels_resting_order_when_market_closes():
    c = cfg("limit")
    c["fw_asset_classes"] = {"us_equity": {"pairs": ["TSLA/USDT:USDT"], "calendar": "nyse", "events_required": False,
                                           "entry_before_close_min": 15}}
    s = strat(config=c, signal_rows=rows(100.0))
    t, o = pending(pair="TSLA/USDT:USDT")
    sat = datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc)
    o.order_date_utc = sat - timedelta(minutes=5)
    assert s.check_entry_timeout(t.pair, t, o, sat) is True and t.cd["entry_cancel_reason"].startswith("gate:")


def test_errors_cancel(monkeypatch):
    s = strat(config=cfg("limit"), signal_rows=rows(100.0))
    t, o = pending()
    monkeypatch.setattr(s, "_order_stop", lambda tr: (_ for _ in ()).throw(RuntimeError("x")))
    assert s.check_entry_timeout(t.pair, t, o, NOW) is True


# ------------------------------------------------------------------ 研究与自检
def test_research_variant_and_auto_requirement(tmp_path, monkeypatch):
    from research import matrix

    assert "fillthru" in matrix.VARIANTS and "fillthru" in matrix.RUN_VARIANTS
    assert "research_limit_penetration_pct" in F.RESEARCH_KEYS
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"fw_entry": {"mode": "maker"}}), "utf-8")
    monkeypatch.setattr(matrix, "CONFIG", str(f))
    assert matrix.entry_mode() == "maker"
    from fwresearch import __main__ as fr

    assert "fillthru" in fr.STRESS_VARIANTS


def test_doctor_entry_checks():
    from s03ft import cli

    out = []
    cli.entry_checks(lambda n, ok, d="": out.append(ok), Path("c.json"), cfg("limit", max_wait_min=90), ROOT)
    assert out == [False]
    for f in ROOT.glob("user_data/config*.json"):
        c = json.loads(f.read_text("utf-8"))
        if "fw_asset_classes" not in c:                                                   # 私有附加配置的示例，不是完整配置
            continue
        assert c.get("fw_entry", {}).get("mode") == "auto", f.name                       # v2.20：默认 auto
        assert c["unfilledtimeout"]["entry"] >= 60, f.name


DATA = ROOT / "user_data" / "data" / "okx" / "futures"


@pytest.mark.skipif(shutil.which("freqtrade") is None or not DATA.exists(), reason="需要 freqtrade 与本地 OKX 测试数据")
def test_real_backtest_limit_mode(tmp_path):
    """真实 freqtrade 回测：limit 模式按策略的 fw_entry_price 挂单，挂满 max_wait_min 撤单；成交价不差于挂单价。"""
    over = tmp_path / "o.json"
    over.write_text(json.dumps({"fw_entry": {"mode": "limit", "max_wait_min": 30}, "unfilledtimeout": UT}), "utf-8")
    cmd = ["freqtrade", "backtesting", "-c", str(ROOT / "user_data" / "config-test-okx.json"), "-c", str(over),
           "--strategy", "SmaCrossExample", "--strategy-path", "examples/strategies", "--timerange", "20261005-20261026",
           "-p", "SOL/USDT:USDT", "BTC/USDT:USDT", "--export", "trades", "--backtest-directory", str(tmp_path), "--cache", "none"]
    if os.environ.get("S03_FT_EXTRA_CONFIG"):
        cmd += ["-c", os.environ["S03_FT_EXTRA_CONFIG"]]
    cmd += ["-c", str(ROOT / "tests" / "limits-test.json"), "-c", str(ROOT / "tests" / "pairs-okx5.json")]                 # v2.23：风险限制没有默认值（只用于测试的示例值）
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env={**os.environ, "S03_EVENTS_REQUIRED": "0"})
    assert r.returncode == 0, r.stderr[-2000:]
    assert "入场下单方式：limit" in r.stdout + r.stderr and "挂单撤单：max_wait" in r.stdout + r.stderr
    from freqtrade.data.btanalysis import load_backtest_data

    t = load_backtest_data(tmp_path)
    assert len(t) > 0
    for _, x in t.iterrows():
        plan = F.decode_plan(x["enter_tag"])
        assert plan["entry"] is not None
        fill = float(x["open_rate"])                       # 导出里没有下单价；成交价按价格精度取整，允许 0.01% 的取整误差
        assert (fill >= plan["entry"] * (1 - 1e-4)) if x["is_short"] else (fill <= plan["entry"] * (1 + 1e-4))
