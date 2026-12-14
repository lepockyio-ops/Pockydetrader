"""v2.51：外部检查的 7 项里先改 1、2、3、6、7（用户决定 2026-12-14）。

1 幸存者偏差：冻结时放宽成交额和上市天数；选币排名、市场广度的成员池在回测里按当时的条件；判定报告显示研究提示。
2 美股永续同方向净敞口：类别 params 单独设 max_net_exposure_r 才生效，β 对 class_reference（QQQ）。
3 总开关：每 check_interval_s 秒才算一次，状态文件按需写。
6 ML05：+1R 门槛在回测里不用当前 K 线的高点（去掉前视）。
7 监控 WebSocket：换代与登记连接加锁，旧一代的连接和消息不再进入新一代。
阈值都是示例值，测试只验证逻辑。
"""
from __future__ import annotations

import json
import os
import sys
import threading
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "user_data" / "strategies", ROOT / "tests", ROOT / "research", ROOT, ROOT / "monitor"):
    sys.path.insert(0, str(p))
import fw_ops as O  # noqa: E402
import fw_regime as RG  # noqa: E402
import fw_selection as L  # noqa: E402
import matrix  # noqa: E402
from s03ft import pairs as P  # noqa: E402
from test_framework_guarantees import NOW, FakeTrade, strat, tag  # noqa: E402

ST = RG.settings({"fw_regime": {"asset": {"fast": 5, "slow": 20}}})


def daily(close, start="2025-01-01", volume=1.0):
    c = np.asarray(close, dtype=float)
    v = np.broadcast_to(np.asarray(volume, dtype=float), c.shape)
    return pd.DataFrame({"date": pd.date_range(start, periods=len(c), freq="1D", tz="UTC"), "open": c, "high": c,
                         "low": c, "close": c, "volume": v})


UP = np.linspace(100, 200, 60)
DOWN = np.linspace(200, 100, 60)


# ------------------------------------------------------------------ 1 幸存者偏差
def test_relax_pairlists_drops_reproducible_filters_only():
    pl = [{"method": "VolumePairList", "number_assets": 1000, "min_value": 5e6}, {"method": "AgeFilter", "min_days_listed": 30},
          {"method": "PriceFilter", "low_price_ratio": 0.002}, {"method": "SpreadFilter", "max_spread_ratio": 0.003}]
    out = P.relax_pairlists(pl)
    assert [p["method"] for p in out] == ["VolumePairList", "PriceFilter", "SpreadFilter"]
    assert out[0]["min_value"] == 0 and out[0]["number_assets"] == 1000
    assert pl[0]["min_value"] == 5e6                                  # 不改原配置
    assert P.pit_filters({"pairlists": pl}) == {"min_quote_volume": 5e6, "min_days_listed": 30}


def test_freeze_relaxed_by_default_and_current_keeps_old(tmp_path, monkeypatch):
    cfg = {"pairlists": [{"method": "VolumePairList", "number_assets": 10, "min_value": 5e6}, {"method": "AgeFilter", "min_days_listed": 30}]}
    (tmp_path / "c.json").write_text(json.dumps(cfg), "utf-8")
    seen = []

    def fake_run(cmd, **kw):
        extra = [json.loads(Path(cmd[i + 1]).read_text("utf-8")) for i, x in enumerate(cmd) if x == "-c" and "s03-freeze-" in cmd[i + 1]]
        seen.append(extra)
        return SimpleNamespace(returncode=0, stdout='["BTC/USDT:USDT", "DEAD/USDT:USDT"]\n', stderr="")

    monkeypatch.setattr(P.subprocess, "run", fake_run)
    assert P.freeze(tmp_path, "c.json", []) == ["BTC/USDT:USDT", "DEAD/USDT:USDT"]
    assert seen[-1] == [{"pairlists": [{"method": "VolumePairList", "number_assets": 10, "min_value": 0}]}]
    ov = json.loads(P.files(tmp_path, "c.json")[1].read_text("utf-8"))
    assert ov["fw_pairs_relaxed"] is True and ov["fw_pit_filters"] == {"min_quote_volume": 5e6, "min_days_listed": 30}
    P.freeze(tmp_path, "c.json", [], current=True)
    assert seen[-1] == []
    assert json.loads(P.files(tmp_path, "c.json")[1].read_text("utf-8"))["fw_pairs_relaxed"] is False


def test_daily_breadth_respects_eligibility():
    d = {f"U{i}": daily(UP) for i in range(5)}
    d.update({f"D{i}": daily(DOWN) for i in range(5)})
    full = RG.daily_breadth(d, ST)
    assert (full["regime"][19:] == 0.0).all()                          # 一半领先一半落后 = 分化
    dates = pd.DatetimeIndex(d["U0"]["date"])
    elig = {f"D{i}": pd.Series(False, index=dates) for i in range(5)}  # 落后的币当时都不满足条件
    only_up = RG.daily_breadth(d, ST, elig)
    assert (only_up["regime"][19:] == 1.0).all() and (only_up["n"][19:] == 5).all()
    late = {k: pd.Series(dates >= dates[40], index=dates) for k in d}  # 第 40 天之前没有一个满足条件
    r = RG.daily_breadth(d, ST, late)
    assert r["regime"][:40].isna().all() and (r["regime"][40:] == 0.0).all()   # 均线仍按完整日线计算


def test_cross_section_excludes_ineligible_pairs():
    st = L.selection_settings({"fw_selection": {"enabled": True}})
    data = {f"P{i}": daily(np.linspace(100, 300, 300) * (1 + i / 100), volume=1e6 * (i + 1)) for i in range(6)}
    feats = {p: L.daily_features(d, st) for p, d in data.items()}
    full = L.cross_section(feats, st)
    dates = pd.DatetimeIndex(data["P0"]["date"])
    elig = {"P5": pd.Series(False, index=dates)}                       # 成交额最高的那个当时不满足条件
    part = L.cross_section(feats, st, elig)
    last = -1
    assert full["P4"]["sel_liq_pct"].iloc[last] > part["P4"]["sel_liq_pct"].iloc[last]   # P4 在剩下的里排第一
    assert part["P5"][["sel_bucket", "sel_liq_pct"]].isna().all().all()
    assert full["P0"]["sel_n"].iloc[last] == 6 and part["P0"]["sel_n"].iloc[last] == 5


def _pit_strat(runmode="backtest", pit=None):
    s = strat(config={"fw_pit_filters": pit} if pit else {})
    s.dp.runmode = SimpleNamespace(value=runmode)
    s.dp.current_whitelist = lambda: ["OLD/USDT:USDT", "NEW/USDT:USDT"]
    data = {"OLD/USDT:USDT": daily(UP, volume=1e6), "NEW/USDT:USDT": daily(UP[:30], start="2025-01-31", volume=1e6)}
    data["OLD/USDT:USDT"].loc[:9, "volume"] = 1.0                     # 前 10 天成交额很小
    s.dp.get_pair_dataframe = lambda p, tf: data.get(p, pd.DataFrame())
    s.dp._exchange = SimpleNamespace(get_option=lambda k: {"ohlcv_volume_currency": "base"}.get(k))
    F = sys.modules["framework_base"]
    F.FrameworkStrategy._pit_start.clear()
    return s, data


def test_pit_daily_volume_and_listing():
    s, data = _pit_strat(pit={"min_quote_volume": 1e6, "min_days_listed": 5})
    old = s._pit_daily("OLD/USDT:USDT", data["OLD/USDT:USDT"])
    assert not old.iloc[:10].any() and old.iloc[10:].all()              # 只看成交额（日线从全体最早开始 = 一直已上市）
    new = s._pit_daily("NEW/USDT:USDT", data["NEW/USDT:USDT"])
    assert not new.iloc[:5].any() and new.iloc[5:].all()               # 上市未满 5 天不计入
    live, _ = _pit_strat(runmode="dry_run", pit={"min_quote_volume": 1e6})
    assert live._pit_daily("OLD/USDT:USDT", data["OLD/USDT:USDT"]) is None    # 实盘不过滤（白名单本身就是当时的）
    nopit, _ = _pit_strat()
    assert nopit._pit_daily("OLD/USDT:USDT", data["OLD/USDT:USDT"]) is None


def test_pairs_notes_and_verdict_report(tmp_path, monkeypatch):
    ov = tmp_path / "ov.json"
    ov.write_text(json.dumps({"exchange": {"pair_whitelist": ["A"]}, "fw_pit_filters": {"min_quote_volume": 1},
                              "fw_pairs_frozen_at": "x"}), "utf-8")
    monkeypatch.setenv("S03_PAIRS_OVERLAY", str(ov))
    notes = matrix.pairs_bias_notes()
    assert any("选币排名和市场广度" in n for n in notes) and any("--current" in n for n in notes)
    assert matrix.pairs_bias_gaps() == []
    ov.write_text(json.dumps({"exchange": {"pair_whitelist": ["A"]}, "fw_pit_filters": {"min_quote_volume": 1},
                              "fw_pairs_relaxed": True}), "utf-8")
    assert not any("--current" in n for n in matrix.pairs_bias_notes())
    from fwresearch import report
    monkeypatch.setattr(report, "stats_md", lambda *a, **k: "# x")
    res = {"idea": "x", "verdict": "通过", "failed": [], "missing": [], "required_stress": [], "stress": {},
           "notes": ["已下架的币不在样本里"], "base": {}, "runs": {}}
    md = report.verdict_md(res)
    assert "研究提示" in md and "已下架的币不在样本里" in md
    assert "研究提示" not in report.verdict_md({**res, "notes": []})


# ------------------------------------------------------------------ 2 美股永续净敞口
QQQ, NVDA, AMD, TSLA = "QQQ/USDT:USDT", "NVDA/USDT:USDT", "AMD/USDT:USDT", "TSLA/USDT:USDT"


def _frames(beta=1.0, n=60, seed=0):
    rng = np.random.default_rng(seed)
    b = rng.normal(0, 0.02, n)
    d = pd.date_range(NOW - timedelta(days=n), periods=n, freq="1D", tz="UTC")
    out = {QQQ: pd.DataFrame({"date": d, "close": 100 * np.cumprod(1 + b)})}
    for i, p in enumerate((NVDA, AMD, TSLA)):
        x = beta * b + rng.normal(0, 0.001, n)
        out[p] = pd.DataFrame({"date": d, "close": 100 * np.cumprod(1 + x)})
    return out


def _us_strat(opens, cls_params=None, ref=True, beta=1.0):
    cfg = {"fw_asset_classes": {"us_equity": {"pairs": [NVDA, AMD, TSLA, QQQ], "calendar": "24x7",
                                              "params": dict(cls_params or {})}}}
    if ref:
        cfg["fw_regime"] = {"class_reference": {"us_equity": QQQ}}
    s = strat({"max_net_exposure_r": 3.0}, open_trades=opens, config=cfg)
    fr = _frames(beta)
    s.dp.get_pair_dataframe = lambda p, tf: fr.get(p, pd.DataFrame())
    return s


def _opens(pairs, short=False):
    risk = 10_000 * 0.005
    out = []
    for p in pairs:
        t = FakeTrade(tag(99.0), 100.0, risk / 1.0, pair=p)
        t.is_short = short
        t.cd["stop_px"] = 101.0 if short else 99.0
        out.append(t)
    return out, risk


def test_us_equity_exposure_off_unless_class_sets_cap():
    opens, risk = _opens([NVDA, AMD, TSLA])
    s = _us_strat(opens)
    assert s._net_exposure_reason(QQQ, False, risk, 10_000, opens, NOW) is None      # 类别没设 = 与 v2.50 相同


def test_us_equity_exposure_uses_qqq_beta_and_class_only():
    opens, risk = _opens([NVDA, AMD])
    s = _us_strat(opens, {"max_net_exposure_r": 2.0}, beta=1.5)
    assert s._exposure_ref(NVDA) == QQQ and s._exposure_ref("ETH/USDT:USDT") == "BTC/USDT:USDT"
    assert s._beta(NVDA, NOW, QQQ) == pytest.approx(1.5, abs=0.1)
    why = s._net_exposure_reason(TSLA, False, risk, 10_000, opens, NOW)
    assert why and "us_equity" in why and "QQQ" in why
    assert s._net_exposure_reason(TSLA, True, risk, 10_000, opens, NOW) is None     # 对冲方向不受限
    crypto, _ = _opens(["ETH/USDT:USDT", "SOL/USDT:USDT", "DOGE/USDT:USDT"])
    assert s._net_exposure_reason(TSLA, False, risk * 0.3, 10_000, crypto, NOW) is None   # 加密货币持仓不计入美股


def test_us_equity_exposure_without_reference_uses_beta_one():
    opens, risk = _opens([NVDA, AMD])
    s = _us_strat(opens, {"max_net_exposure_r": 2.0}, ref=False, beta=0.2)
    assert s._exposure_ref(NVDA) is None
    assert "β 对 无参考" in s._net_exposure_reason(TSLA, False, risk, 10_000, opens, NOW)


def test_class_cap_cannot_be_looser_than_framework():
    s = _us_strat([], {"max_net_exposure_r": 5.0})
    with pytest.raises(ValueError):
        s.fw_for(NVDA)


# ------------------------------------------------------------------ 3 总开关节流
def test_kill_settings_intervals():
    c = O.kill_settings({})
    assert c["check_interval_s"] == 15 and c["write_interval_s"] == 60
    for bad in ({"check_interval_s": -1}, {"check_interval_s": 301}, {"write_interval_s": "x"}):
        with pytest.raises(ValueError):
            O.kill_settings({"fw_kill_switch": bad})


def test_kill_switch_throttled_and_writes_sparingly(tmp_path, monkeypatch):
    cfg = {"user_data_dir": str(tmp_path), "fw_kill_switch": {"enabled": True, "daily_dd_pct": 3.0}}
    s = strat(config=cfg)
    calls = []
    eq = iter([10_000.0, 9_990.0, 9_980.0, 9_600.0])
    monkeypatch.setattr(s, "_equity_with_upnl", lambda: calls.append(1) or next(eq))
    f = tmp_path / "fw_kill.json"
    s.bot_loop_start(NOW)
    assert len(calls) == 1 and f.exists()
    for k in range(1, 3):
        s.bot_loop_start(NOW + timedelta(seconds=5 * k))               # 15 秒内不再取行情
    assert len(calls) == 1
    s.bot_loop_start(NOW + timedelta(seconds=15))
    assert len(calls) == 2 and json.loads(f.read_text("utf-8"))["last_equity"] == 10_000.0   # 60 秒内不重写
    s.bot_loop_start(NOW + timedelta(seconds=61))
    assert json.loads(f.read_text("utf-8"))["last_equity"] == 9_980.0
    s.bot_loop_start(NOW + timedelta(seconds=76))                      # 触发：立即写
    st = json.loads(f.read_text("utf-8"))
    assert st["killed"] and "4.00%" in st["reason"]


# ------------------------------------------------------------------ 6 ML05 +1R 去掉前视
def _ml05():
    import MartinLukML05 as M
    s = M.MartinLukML05.__new__(M.MartinLukML05)
    s.config = {"fw_selection": {"enabled": False}}
    s.dp = SimpleNamespace(runmode=SimpleNamespace(value="backtest"), get_pair_dataframe=lambda p, tf: pd.DataFrame(),
                           current_whitelist=lambda: [])
    return s


class Tr(SimpleNamespace):
    def get_custom_data(self, k):
        return self.cd.get(k)

    def set_custom_data(self, k, v):
        self.cd[k] = v


ROW = pd.Series({"d_ema9_1d": 101.0, "d_adr_1d": 0.04})


def test_ml05_trail_gate_ignores_current_candle_high_in_backtest():
    s = _ml05()
    t0 = pd.Timestamp(NOW)
    t = Tr(is_short=False, open_rate=100.0, amount=1.0, open_date_utc=(t0 - pd.Timedelta(hours=1)).to_pydatetime(),
           max_rate=100.5, min_rate=None, cd={"stop_px": 98.0, "init_amount": 1.0})
    below = 101.0 * (1 - 0.01) - 0.01                                  # 低于 EMA9 − 缓冲
    assert s.strategy_exit("X", t, t0.to_pydatetime(), below, ROW) is None
    t.max_rate = 103.0                                                 # 这根 K 线的高点才到 +1R（R = 2）
    t1 = (t0 + pd.Timedelta(minutes=5)).to_pydatetime()
    assert s.strategy_exit("X", t, t1, below, ROW) is None              # 回测：开盘时还不知道这个高点
    t2 = (t0 + pd.Timedelta(minutes=10)).to_pydatetime()
    assert s.strategy_exit("X", t, t2, below, ROW) == "ml05_trail_ema9_long"   # 下一根 K 线：上一根的高点已知
    live = _ml05()
    live.dp.runmode = SimpleNamespace(value="dry_run")
    t = Tr(is_short=False, open_rate=100.0, amount=1.0, open_date_utc=(t0 - pd.Timedelta(hours=1)).to_pydatetime(),
           max_rate=103.0, min_rate=None, cd={"stop_px": 98.0, "init_amount": 1.0})
    assert live.strategy_exit("X", t, t1, below, ROW) == "ml05_trail_ema9_long"   # 实盘 max_rate 只含已发生的价格


def test_ml05_short_gate_same_rule():
    s = _ml05()
    t0 = pd.Timestamp(NOW)
    row = pd.Series({"d_ema9_1d": 99.0, "d_adr_1d": 0.04})
    t = Tr(is_short=True, open_rate=100.0, amount=1.0, open_date_utc=(t0 - pd.Timedelta(hours=1)).to_pydatetime(),
           max_rate=None, min_rate=97.0, cd={"stop_px": 102.0, "init_amount": 1.0})
    above = 99.0 * 1.01 + 0.01
    assert s.strategy_exit("X", t, t0.to_pydatetime(), above, row) is None
    assert s.strategy_exit("X", t, (t0 + pd.Timedelta(minutes=5)).to_pydatetime(), above, row) == "ml05_trail_ema9_short"


# ------------------------------------------------------------------ 7 监控 WebSocket
def test_ws_old_generation_not_registered_and_messages_dropped(tmp_path, monkeypatch):
    from binance_monitor import BinanceMonitor, MonitorConfig
    m = BinanceMonitor(MonitorConfig(journal_path=str(tmp_path / "a.jsonl"), webhook_port=0))
    got = []
    monkeypatch.setattr(m, "on_message", lambda raw: got.append(raw))
    m._on_ws_message(m._ws_gen, "a")
    old = m._ws_gen
    m.reconnect()                                                      # 未运行：只换代，不起新线程
    m._on_ws_message(old, "b")
    m._on_ws_message(m._ws_gen, "c")
    assert got == ["a", "c"]

    created = []

    class FakeApp:
        def __init__(self, url, **kw):
            created.append(self)

        def run_forever(self, **kw):
            raise AssertionError("旧一代的连接不应运行")

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "websocket", SimpleNamespace(WebSocketApp=FakeApp))
    m.feed = SimpleNamespace(ws_specs=lambda pairs: [("wss://x", [])], ping_s=0)
    real_specs = m.feed.ws_specs

    def specs_then_bump(pairs):                                        # 线程通过代数检查之后、登记之前发生重连
        r = real_specs(pairs)
        with m._ws_lock:
            m._ws_gen += 1
        return r

    m.feed.ws_specs = specs_then_bump
    gen = m._ws_gen
    th = threading.Thread(target=m._ws_thread, args=(gen, 0))
    th.start()
    th.join(5)
    assert not th.is_alive() and len(created) == 1 and m._sockets == []
