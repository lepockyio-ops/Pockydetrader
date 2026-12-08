"""v2.22：新闻从“只拦截”改为“辅助交易”：事件分类（rule / tag）、事件文件、EQN 事件触发、给策略的数据列、按方向守卫、
立即重新评估、新闻单去重、实盘影子账本、回测历史与研究缺口。"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "monitor"))
sys.path.insert(0, str(ROOT))
import framework_base as F  # noqa: E402
import fw_news as N  # noqa: E402
from fwresearch import eqn  # noqa: E402
from fwresearch import news_events as ne  # noqa: E402
from test_framework_guarantees import NOW, FakeTrade, strat  # noqa: E402


def item(text, coins=(), received=NOW, published=None, ai_type=None, source="eqn", iid=1):
    return {"source": source, "id": iid, "category": "main", "title": text[:50], "content": text, "coins": list(coins),
            "ai_type": ai_type, "link": "https://eqn.news/main/1", "received_at": received.isoformat(),
            "create_time_utc": (published or received).isoformat()}


# ------------------------------------------------------------------ 分类：rule / tag
def test_defi_hack_is_attributed_to_its_token_not_to_eth():
    evs = ne.events_for_item(item("DeFi 借贷协议 Abracadabra 遭黑客攻击，损失约 1,300 枚 ETH", ["SPELL", "ETH"]))
    assert [(e["target"], e["category"], e["bias"], e["attribution"]) for e in evs] == [("SPELL", "security", "bearish", "tag")]


def test_rule_attribution_for_majors_and_venues():
    got = {(e["target"], e["category"], e["attribution"]) for e in ne.events_for_item(item("Solana 网络宕机，停止出块"))}
    assert ("SOL", "outage", "rule") in got
    got = {(e["target"], e["category"]) for e in ne.events_for_item(item("币安暂停提币，原因未知"))}
    assert ("@binance", "withdrawal_halt") in got


def test_tag_attribution_limits_and_exclusions():
    assert ne.events_for_item(item("某协议遭黑客攻击", ["AAA", "BBB", "CCC"])) == []          # 标签太多，归属不清
    assert ne.events_for_item(item("某协议被盗资金已追回", ["AAA"])) == []                   # 已解决
    assert ne.events_for_item(item("建议用户防范黑客攻击", ["AAA"])) == []                   # 提醒句
    assert ne.events_for_item(item("USDC 脱锚", ["USDC"])) == []                              # 稳定币不按标签归属
    lst = ne.events_for_item(item("币安将上线 XYZ 永续合约", ["XYZ"], ai_type="listing"))
    assert [(e["target"], e["category"], e["bias"]) for e in lst] == [("XYZ", "listing", "bullish")]
    dl = ne.events_for_item(item("Binance will delist XYZ", ["XYZ"], ai_type="delisting"))
    assert {e["category"] for e in dl if e["target"] == "XYZ"} == {"delisting"}


def test_bias_tables_match():
    assert ne.BIAS == N.BIAS


def test_store_merges_same_event_and_writes(tmp_path):
    st = ne.EventStore(tmp_path / "ev.json")
    a = ne.events_for_item(item("Abracadabra 遭黑客攻击", ["SPELL"], received=NOW))
    b = ne.events_for_item(item("Abracadabra hacked", ["SPELL"], received=NOW + timedelta(minutes=5), source="blockbeats"))
    assert len(st.add(a)) == 1 and st.add(b) == []
    assert st.events[0]["sources"] == ["eqn", "blockbeats"]
    st.write(NOW + timedelta(minutes=6), {"eqn_ws": {"ok": True}})
    data = json.loads((tmp_path / "ev.json").read_text("utf-8"))
    assert data["ok"] is True and len(data["events"]) == 1
    st2 = ne.EventStore(tmp_path / "ev.json", keep_hours=1)
    st2.write(NOW + timedelta(hours=3), {"x": {"ok": False}})
    assert json.loads((tmp_path / "ev.json").read_text("utf-8"))["events"] == []


# ------------------------------------------------------------------ EQN
class FakeClient:
    def __init__(self, pages):
        self.pages = list(pages)

    def news(self, channel="all", limit=50, before=None, conditional=False):
        return self.pages.pop(0) if self.pages else None


def rest(no, text, coins, t):
    return {"no": no, "time": t.isoformat().replace("+00:00", "Z"), "channels": ["main"], "source": "X", "zh": text, "en": None,
            "coins": coins, "url": f"https://eqn.news/main/{no}", "source_url": None, "ai": None}


def test_runner_startup_items_are_not_fresh_and_new_items_trigger(tmp_path):
    old = NOW - timedelta(hours=2)
    c = FakeClient([[rest(1, "Abracadabra 遭黑客攻击", ["SPELL"], old)],
                    [rest(2, "Radiant Capital 遭黑客攻击", ["RDNT"], NOW - timedelta(seconds=20)),
                     rest(1, "Abracadabra 遭黑客攻击", ["SPELL"], old)]])
    r = eqn.Runner(str(tmp_path / "ev.json"), str(tmp_path / "arch"), client=c)
    first = r.poll_once(NOW)
    assert first and first[0]["received_utc"] == old.isoformat()         # 启动时的旧快讯：收到时间按发布时间
    assert not N.is_fresh(first[0], NOW, N.settings({}))
    new = r.poll_once(NOW)
    assert [e["target"] for e in new] == ["RDNT"] and new[0]["latency_s"] == 20.0
    data = json.loads((tmp_path / "ev.json").read_text("utf-8"))
    assert {e["target"] for e in data["events"]} == {"SPELL", "RDNT"} and data["sources"]["eqn_rest"]["ok"]


def test_ws_frames_and_pong(tmp_path):
    r = eqn.Runner(str(tmp_path / "ev.json"), str(tmp_path / "arch"), client=FakeClient([]))
    assert r.on_ws_message("pong", NOW) == []
    frame = {"source_name": "EquationNews", "news_title": "Radiant Capital 遭黑客攻击", "coins_included": ["RDNT"],
             "url": None, "timestamp": int(NOW.timestamp()) - 3}
    got = r.on_ws_message(json.dumps(frame), NOW)
    assert got and got[0]["target"] == "RDNT" and got[0]["source"] == "eqn_ws" and got[0]["latency_s"] == 3.0
    assert r.on_ws_message("not json", NOW) == []


def test_runner_async_ws_reconnects_and_writes(tmp_path):
    frames = [json.dumps({"news_title": "Radiant Capital 遭黑客攻击", "coins_included": ["RDNT"], "timestamp": int(NOW.timestamp())})]
    calls = []

    class WS:
        async def __aenter__(self):
            calls.append(1)
            if len(calls) == 1:
                raise OSError("boom")                     # 第一次连不上：重连
            return self

        async def __aexit__(self, *a):
            return False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if frames:
                return frames.pop()
            await asyncio.sleep(10)
            raise StopAsyncIteration

        async def send(self, m):
            pass

    r = eqn.Runner(str(tmp_path / "ev.json"), str(tmp_path / "arch"), poll_s=0.05, client=FakeClient([]), connect=lambda u: WS())

    async def main():
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(2.5, stop.set)
        await r.run(stop)

    asyncio.run(main())
    data = json.loads((tmp_path / "ev.json").read_text("utf-8"))
    assert len(calls) >= 2 and any(e["target"] == "RDNT" for e in data["events"])


# ------------------------------------------------------------------ 框架：守卫、数据列
def ev(target, cat, received=NOW, until_h=6, attribution="rule", published=None, eid=None):
    return {"id": eid or f"{target}-{cat}", "target": target, "category": cat, "bias": N.BIAS[cat], "attribution": attribution,
            "received_utc": received.isoformat(), "published_utc": (published or received).isoformat(),
            "until_utc": (received + timedelta(hours=until_h)).isoformat(), "source": "eqn", "title": "t", "url": ""}


def test_direction_aware_guard():
    t = NOW + timedelta(minutes=1)
    evs = [ev("SPELL", "security"), ev("XYZ", "listing"), ev("@okx", "withdrawal_halt")]
    assert N.guard(evs, "SPELL", "binance", False, t) == "security:SPELL"      # 利空拦做多
    assert N.guard(evs, "SPELL", "binance", True, t) is None                   # 放行做空
    assert N.guard(evs, "XYZ", "binance", True, t) == "listing:XYZ"            # 利好拦做空
    assert N.guard(evs[:2], "XYZ", "binance", False, t) is None                # 利好放行做多（v2.32：去掉 @okx，否则会被全市场利空拦）
    assert N.guard(evs, "BTC", "okx", True, t) is None                         # v2.32：交易所级 = 全市场利空，放行做空
    assert N.guard(evs, "BTC", "okx", False, t) == "withdrawal_halt:@okx"      # 本交易所出事：拦做多
    assert N.guard(evs, "ETH", "hyperliquid", False, t) == "withdrawal_halt:@okx"   # 其他交易所出事：也拦做多（任何币种）
    assert N.guard(evs, "ETH", "hyperliquid", True, t) is None
    assert N.guard(evs, "SPELL", "binance", False, NOW + timedelta(hours=7)) is None


@pytest.mark.parametrize("pair,coin", [("1000PEPE/USDT:USDT", "PEPE"), ("kPEPE/USDC:USDC", "PEPE"), ("SOL/USDT:USDT", "SOL"),
                                       ("XYZ-AAPL/USDC:USDC", "XYZ-AAPL"), ("1INCH/USDT:USDT", "1INCH")])
def test_coin_of(pair, coin):
    assert N.coin_of(pair) == coin


def test_live_columns_only_last_row_and_fresh():
    dates = pd.Series(pd.date_range(NOW - timedelta(minutes=45), periods=3, freq="15min", tz="UTC"))
    cfg = N.settings({})
    c = N.live_columns(dates, "SPELL", "binance", [ev("SPELL", "security", NOW - timedelta(seconds=30))], NOW, cfg)
    assert list(c["news_bias"]) == [0, 0, -1] and c["news_category"].iloc[-1] == "security" and c["news_age_s"].iloc[-1] == 30
    stale = N.live_columns(dates, "SPELL", "binance", [ev("SPELL", "security", NOW - timedelta(seconds=400))], NOW, cfg)
    assert stale["news_bias"].iloc[-1] == 0
    old_pub = ev("SPELL", "security", NOW - timedelta(seconds=10), published=NOW - timedelta(hours=1))
    assert N.live_columns(dates, "SPELL", "binance", [old_pub], NOW, cfg)["news_bias"].iloc[-1] == 0   # 旧闻重发
    vr = N.live_columns(dates, "BTC", "binance", [ev("@binance", "outage", NOW - timedelta(hours=1))], NOW, cfg)
    assert vr["news_venue_risk"].iloc[-1] == 1


def test_backtest_columns_respect_latency():
    dates = pd.Series(pd.date_range("2026-10-08 02:00", periods=12, freq="15min", tz="UTC"))
    cfg = N.settings({})
    r = datetime(2026, 10, 8, 3, 7, 20, tzinfo=timezone.utc)
    c = N.backtest_columns(dates, 900, "SOL", "binance", [ev("SOL", "security", r)], cfg)
    row = c.index[c["news_bias"] == -1]
    assert len(row) == 1 and dates[row[0]] == pd.Timestamp("2026-10-08 03:00", tz="UTC")    # 03:15 收盘 ≥ 03:08:20 → 03:15 开盘成交
    r2 = datetime(2026, 10, 8, 3, 14, 30, tzinfo=timezone.utc)                            # 加 60 秒延迟后越过 03:15
    c2 = N.backtest_columns(dates, 900, "SOL", "binance", [ev("SOL", "security", r2)], cfg)
    assert dates[c2.index[c2["news_bias"] == -1][0]] == pd.Timestamp("2026-10-08 03:15", tz="UTC")


def test_settings_validation():
    assert N.settings({})["live_orders"] is False
    with pytest.raises(ValueError):
        N.settings({"fw_news": {"bogus": 1}})
    with pytest.raises(ValueError):
        N.settings({"fw_news": {"signal_max_age_s": 0}})
    with pytest.raises(ValueError):
        N.settings({"fw_news": {"live_orders": "yes"}})


# ------------------------------------------------------------------ 框架集成
def write_events(path, events, gen=NOW):
    path.write_text(json.dumps({"generated_at": gen.isoformat(), "ok": True, "sources": {"eqn_ws": {"ok": True}}, "events": events}),
                    "utf-8")


def news_strat(tmp_path, events, config=None, open_trades=(), gen=NOW):
    f = tmp_path / "ev.json"
    write_events(f, events, gen)
    F.FrameworkStrategy._news_cache = {}
    s = strat({"news_events_file": str(f)}, open_trades=open_trades, config=config)
    s.uses_news = True
    return s


def test_framework_guard_uses_events_file_and_direction(tmp_path):
    s = news_strat(tmp_path, [ev("SPELL", "security")])
    t = NOW + timedelta(minutes=1)
    assert s._news_block("SPELL/USDT:USDT", t) == "security:SPELL"
    assert s._news_block("SPELL/USDT:USDT", t, True) is None
    write_events(tmp_path / "ev.json", [ev("SPELL", "security")], gen=NOW - timedelta(hours=2))   # 文件过期：忽略
    F.FrameworkStrategy._news_cache = {}
    assert s._news_block("SPELL/USDT:USDT", t) is None


def test_plan_carries_news_id_and_advise_entry():
    p = F.decode_plan(F.encode_plan(102.0, 99.0, NOW, "u", None, "taker", "ab12"))
    assert p["news"] == "ab12" and p["user"] == "u" and p["mode"] == "taker"
    assert F.decode_plan(F.encode_plan(102.0, 99.0, NOW))["news"] is None


def test_advise_entry_adds_columns_and_encodes_event(tmp_path):
    now = datetime.now(timezone.utc)
    s = news_strat(tmp_path, [ev("SPELL", "security", now - timedelta(seconds=5), eid="e1")], gen=now)
    df = pd.DataFrame({"date": pd.date_range(now - timedelta(minutes=45), periods=3, freq="15min", tz="UTC"),
                       "close": [100.0] * 3, "volume": [1.0] * 3})

    def entry(self, d, md):
        m = d["news_bias"] == -1
        d.loc[m, ["enter_short", "fw_stop", "fw_news_ev"]] = (1, 102.0, d.loc[m, "news_event_id"].iloc[0] if m.any() else None)
        return d

    F.FrameworkStrategy.populate_entry_trend, old = entry, F.FrameworkStrategy.populate_entry_trend
    type(s).populate_entry_trend, old2 = entry, type(s).populate_entry_trend
    try:
        out = s.advise_entry(df, {"pair": "SPELL/USDT:USDT"})
    finally:
        F.FrameworkStrategy.populate_entry_trend, type(s).populate_entry_trend = old, old2
    assert set(N.COLUMNS) <= set(out.columns)
    assert out["enter_short"].iloc[-1] == 1 and F.decode_plan(out["enter_tag"].iloc[-1])["news"] == "e1"


def test_trigger_reanalyzes_affected_pairs(tmp_path):
    s = news_strat(tmp_path, [ev("SPELL", "security", eid="a")])
    s.dp.current_whitelist = lambda: ["SPELL/USDT:USDT", "BTC/USDT:USDT", "1000PEPE/USDT:USDT"]
    s._IStrategy__last_candle_seen_per_pair = {"SPELL/USDT:USDT": 1, "BTC/USDT:USDT": 1, "1000PEPE/USDT:USDT": 1}
    assert s._news_trigger(NOW) == []                                          # 启动：只记住已有事件
    write_events(tmp_path / "ev.json", [ev("SPELL", "security", eid="a"), ev("PEPE", "delisting", eid="b"),
                                         ev("@binance", "outage", eid="c")])
    F.FrameworkStrategy._news_cache = {}
    assert s._news_trigger(NOW) == ["1000PEPE/USDT:USDT"]
    assert set(s._IStrategy__last_candle_seen_per_pair) == {"SPELL/USDT:USDT", "BTC/USDT:USDT"}
    assert s._news_trigger(NOW) == []


def ntag(nid, stop=102.0, cap=99.0):
    return F.encode_plan(stop, cap, NOW - timedelta(minutes=15), "", None, "taker", nid)


def test_news_entry_dedup_and_dry_run_allowed(tmp_path):
    cfg = {"fw_entry": {"mode": "auto"}, "dry_run": True}
    s = news_strat(tmp_path, [ev("BTC", "security", eid="e1")], config=cfg)
    assert s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, ntag("e1"), "short") is True
    done = FakeTrade(ntag("e1"), 100.0, 1.0)
    s2 = news_strat(tmp_path, [ev("BTC", "security", eid="e1")], config=cfg, open_trades=[done])
    assert s2._news_entry_ok("BTC/USDT:USDT", F.decode_plan(ntag("e1")), 100.0, "short", NOW) is False


def test_live_news_orders_go_to_shadow_ledger(tmp_path):
    cfg = {"fw_entry": {"mode": "auto"}, "dry_run": False, "user_data_dir": str(tmp_path)}
    s = news_strat(tmp_path, [ev("BTC", "security", eid="e1")], config=cfg)
    s.version_info = lambda refresh=False: {"params_hash": "x" * 64}
    assert s._news_entry_ok("BTC/USDT:USDT", F.decode_plan(ntag("e1")), 100.0, "short", NOW) is False
    rec = json.loads((tmp_path / "news_shadow.jsonl").read_text("utf-8").splitlines()[0])
    assert rec["pair"] == "BTC/USDT:USDT" and rec["event"]["category"] == "security" and rec["stop"] == 102.0
    s.config["fw_news"] = {"live_orders": True}                              # 你放开之后才真实下单
    assert s._news_entry_ok("BTC/USDT:USDT", F.decode_plan(ntag("e1")), 100.0, "short", NOW) is True
    s.config.update({"fw_news": {}, "fw_testnet_only": True})               # 官方模拟盘：可以下单
    assert s._news_entry_ok("BTC/USDT:USDT", F.decode_plan(ntag("e1")), 100.0, "short", NOW) is True


def test_shadow_report(tmp_path):
    led = tmp_path / "s.jsonl"
    led.write_text(json.dumps({"time": "2026-10-08T03:00:00+00:00", "pair": "SOL/USDT:USDT", "side": "short", "rate": 100.0,
                               "stop": 102.0, "event": {"category": "security", "attribution": "rule"}}) + "\n", "utf-8")
    d = pd.date_range("2026-10-08 03:00", periods=24 * 12 + 1, freq="5min", tz="UTC")
    close = [100.0 - 0.01 * i for i in range(len(d))]
    pd.DataFrame({"date": d, "open": close, "high": [c + 0.1 for c in close], "low": [c - 0.1 for c in close], "close": close,
                  "volume": 1.0}).to_feather(tmp_path / "SOL_USDT_USDT-5m-futures.feather")
    r = ne.shadow_report(led, tmp_path, "5m")
    assert r["n"] == 1 and r["rows"][0]["stop_hit_s"] is None and r["rows"][0]["R_3600s"] == pytest.approx(0.06, abs=0.01)


def test_research_requires_news_history(tmp_path):
    import importlib
    sys.path.insert(0, str(ROOT / "research"))
    matrix = importlib.import_module("matrix")
    assert "没有新闻事件历史" in matrix.news_history_gaps("20261001-20261020", "")[0]
    h = tmp_path / "h.json"
    h.write_text(json.dumps({"coverage": {"since": "2026-10-10T00:00:00+00:00", "until": "2026-10-20T00:00:00+00:00",
                                          "contains_backfill": True}, "events": []}), "utf-8")
    g = matrix.news_history_gaps("20261001-20261020", str(h))
    assert len(g) == 1 and "才有" in g[0]
    assert any("回填" in n for n in matrix.news_history_notes(str(h)))
    assert "S03_NEWS_EVENTS_HISTORY" in matrix.FINGERPRINT_ENV


def test_history_from_archive():
    items = [item("Abracadabra 遭黑客攻击", ["SPELL"], received=NOW, iid=1),
             item("Abracadabra 遭黑客攻击", ["SPELL"], received=NOW, iid=1),                      # 重复
             {**item("Radiant 遭黑客攻击", ["RDNT"], received=NOW + timedelta(hours=1), iid=2), "backfill": True}]
    h = ne.history(items)
    assert [e["target"] for e in h["events"]] == ["SPELL", "RDNT"] and h["coverage"]["contains_backfill"] is True


def test_monitor_events_file_alert():
    from alerts_core import AlertConfig, AlertEngine
    e = AlertEngine(AlertConfig(), clock=lambda: 1000.0)
    assert e.check_news_guard("/x/ev.json", 1000.0 - 60, 1000.0, 120, "SYSTEM:eqn") == []
    a = e.check_news_guard("/x/ev.json", 1000.0 - 300, 1000.0, 120, "SYSTEM:eqn")
    assert a and a[0].coin == "SYSTEM:eqn"


def test_example_strategy_shorts_on_trusted_bearish_events():
    sys.path.insert(0, str(ROOT / "examples" / "strategies"))
    from NewsEventExample import NewsEventExample
    s = NewsEventExample.__new__(NewsEventExample)
    df = pd.DataFrame({"close": [100.0] * 4, "volume": [1.0] * 4, "news_bias": [-1, -1, 1, -1],
                       "news_category": ["security", "unlock", "listing", "security"],
                       "news_attribution": ["tag", "rule", "rule", "rule"], "news_venue_risk": [0, 0, 0, 1],
                       "news_event_id": ["a", "b", "c", "d"]})
    out = s.populate_entry_trend(df, {})
    assert list(out["enter_short"].fillna(0)) == [1, 0, 0, 0] and out["fw_news_ev"].iloc[0] == "a"
    assert out["fw_stop"].iloc[0] == pytest.approx(102.0)
    assert SimpleNamespace is not None
