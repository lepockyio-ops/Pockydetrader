"""v2.25：事件守卫并入新闻：快讯确认了宏观数据的发布时间（预告）或已经公布（确认）后才拦截；官方日历守卫改为可选、默认关闭。"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))
import framework_base as F  # noqa: E402
import fw_news as N  # noqa: E402
from fwresearch import blockbeats as bb  # noqa: E402
from fwresearch import news_events as ne  # noqa: E402
from test_framework_guarantees import strat, tag  # noqa: E402

PUB = datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)                  # 北京时间 12-09（周三）14:00


def item(text, pub=PUB, source="odaily", iid=1):
    return {"source": source, "id": iid, "category": "all", "title": text[:40], "content": text,
            "received_at": pub.isoformat(), "create_time_utc": pub.isoformat()}


def macro(text, pub=PUB):
    return sorted((e["target"], e["attribution"], e["scheduled_utc"][:16]) for e in ne.macro_events_for_item(item(text, pub)))


@pytest.mark.parametrize("text,want", [
    ("美国 11 月 CPI 数据将于北京时间今晚 21:30 公布，市场预期同比 2.7%。", [("*:CPI", "scheduled", "2026-12-09T13:30")]),
    ("今晚关注：21:30 美国11月CPI；次日凌晨3:00 美联储FOMC利率决议",
     [("*:CPI", "scheduled", "2026-12-09T13:30"), ("*:FOMC", "scheduled", "2026-12-09T19:00")]),
    ("美联储将于北京时间12月11日凌晨3点公布利率决议", [("*:FOMC", "scheduled", "2026-12-10T19:00")]),
    ("本周看点：周五 21:30 美国非农就业报告", [("*:NFP", "scheduled", "2026-12-11T13:30")]),
    ("US CPI will be released at 8:30 a.m. ET", [("*:CPI", "scheduled", "2026-12-09T13:30")]),
    ("美国11月CPI同比上涨2.7%，预期2.8%，前值2.6%。", [("*:CPI", "released", "2026-12-09T06:00")]),
    ("美联储宣布维持基准利率不变", [("*:FOMC", "released", "2026-12-09T06:00")]),
    ("此前公布的美国 CPI 数据显示通胀回落", []),
    ("交易员预计美联储明年降息两次", []),                                    # 没有时间、也不是公布结果
    ("美国 CPI 将公布，敬请关注", []),                                         # 预告解析不出时间：不生成（宁可漏，不乱拦）
    ("美股 CPU 芯片股上涨 3%", []),
])
def test_macro_parsing(text, want):
    assert macro(text) == want


def test_scheduled_and_released_merge_into_one_event(tmp_path):
    st = ne.EventStore(tmp_path / "ev.json")
    a = ne.events_for_item(item("美国 11 月 CPI 数据将于北京时间今晚 21:30 公布"))
    b = ne.events_for_item({**item("美国11月CPI同比上涨2.7%，预期2.8%", PUB.replace(hour=13, minute=31), "eqn", 2)})
    assert len(st.add(a)) == 1 and st.add(b) == []
    assert st.events[0]["attribution"] == "released" and "released_utc" in st.events[0]


def ev(kind, sched, received=PUB):
    return {"id": kind, "target": f"*:{kind}", "category": "macro", "bias": "neutral", "attribution": "scheduled",
            "scheduled_utc": sched.isoformat(), "received_utc": received.isoformat(),
            "until_utc": (sched + timedelta(hours=6)).isoformat()}


def test_macro_guard_window_blocks_both_directions():
    cfg = N.settings({})
    sched = PUB + timedelta(hours=7, minutes=30)
    e = [ev("CPI", sched)]
    assert N.guard(e, "BTC", "binance", False, sched - timedelta(minutes=121), cfg) is None
    assert N.guard(e, "BTC", "binance", False, sched - timedelta(minutes=119), cfg).startswith("macro:CPI")
    assert N.guard(e, "SOL", "okx", True, sched + timedelta(minutes=59), cfg).startswith("macro:CPI")
    assert N.guard(e, "BTC", "binance", True, sched + timedelta(minutes=61), cfg) is None
    late = [ev("CPI", sched, received=sched - timedelta(minutes=30))]                 # 快讯到之前不知道有这个事件
    assert N.guard(late, "BTC", "binance", False, sched - timedelta(minutes=60), cfg) is None
    assert N.guard(e, "BTC", "binance", False, sched, N.settings({"fw_news": {"macro_guard": False}})) is None


def test_settings_validation():
    with pytest.raises(ValueError):
        N.settings({"fw_news": {"macro_guard": "yes"}})
    with pytest.raises(ValueError):
        N.settings({"fw_news": {"macro_before_min": -1}})


def test_blocks_file_carries_macro_and_framework_blocks(tmp_path):
    now = datetime.now(timezone.utc)
    f = tmp_path / "nb.json"
    txt = f"美国 CPI 数据将于北京时间 {(now + timedelta(minutes=30)).astimezone(ne.CN_TZ_INFO):%H:%M} 公布"
    blocks = bb.build_blocks([item(txt, now)], now)
    assert [b["category"] for b in blocks] == ["macro"] and bb.blocked("BTC", "binance", blocks) is None
    bb.write_guard(f, blocks, now, ok=True)
    F.FrameworkStrategy._news_cache = {}
    s = strat({"news_file": str(f)})
    assert s._news_block("BTC/USDT:USDT", now).startswith("macro:CPI")
    assert s._news_block("ETH/USDT:USDT", now, True).startswith("macro:CPI")
    assert s.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", now, tag(99.0), "long") is False


def test_calendar_guard_is_optional_by_default(tmp_path):
    s = strat()
    s.framework_params = {"event_file": str(tmp_path / "missing.json"), "event_file_required": True}
    ok, reason, times = s._calendar(datetime.now(timezone.utc))
    assert ok and times == [] and "关闭" in reason                                     # 没有日历文件也不拒绝入场
    assert F.FW_DEFAULTS["event_calendar_guard"] is False


def test_columns_mark_macro_window():
    cfg = N.settings({})
    sched = datetime(2026, 12, 9, 13, 30, tzinfo=timezone.utc)
    dates = pd.Series(pd.date_range("2026-12-09 10:00", periods=20, freq="15min", tz="UTC"))
    c = N.backtest_columns(dates, 900, "BTC", "binance", [ev("CPI", sched)], cfg)
    marked = dates[c["news_macro"] == 1]
    assert marked.min() + pd.Timedelta(minutes=15) >= pd.Timestamp(sched) - pd.Timedelta(minutes=120)
    assert marked.max() + pd.Timedelta(minutes=15) <= pd.Timestamp(sched) + pd.Timedelta(minutes=60)
    live = N.live_columns(dates, "BTC", "binance", [ev("CPI", sched)], sched - timedelta(minutes=10), cfg)
    assert live["news_macro"].iloc[-1] == 1


def test_eqn_runner_produces_macro_events(tmp_path):
    from fwresearch import eqn
    r = eqn.Runner(str(tmp_path / "ev.json"), str(tmp_path / "arch"), client=type("C", (), {"news": lambda *a, **k: None})())
    frame = {"news_title": "美国 11 月 CPI 数据将于北京时间今晚 21:30 公布", "coins_included": [], "timestamp": int(PUB.timestamp())}
    got = r.on_ws_message(json.dumps(frame), PUB)
    assert got and got[0]["target"] == "*:CPI" and got[0]["scheduled_utc"].startswith("2026-12-09T13:30")


def test_recap_hours_after_release_does_not_open_new_window(tmp_path):
    st = ne.EventStore(tmp_path / "ev.json")
    first = ne.events_for_item(item("美国 11 月失业率录得 6.4%，前值 6.70%，预期 6.60%。", PUB))
    recap = ne.events_for_item(item("美国劳工统计局（BLS）数据显示，11 月失业率从 10 月的 4.1%降至 4.0%", PUB + timedelta(hours=4), iid=2))
    assert first and recap and len(st.add(first)) == 1 and st.add(recap) == []
    assert macro("截至周五 15:00 UTC，CME FedWatch 显示，交易员预计美联储 12 月 9 日加息 25 个基点的概率为 94.6%") == []
    assert macro("美国 11 月非农公布前，据 CME：美联储 12 月维持利率不变的概率为 0%") == []
