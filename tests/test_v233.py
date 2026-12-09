"""v2.33：交易所级新闻事件按“件”算（后续报道不续期、守卫封顶 12 小时）、后续 / 利好报道不生成事件、enforcement 收紧。

背景（用户报告，2026-12-09）：2026 年 10 月底币安被盗后，约 120 条后续报道每条都新开一个 24 小时的 security 事件，
窗口首尾相接，10 月 29 日到 12 月 1 日几乎连续拦截做多（回测 614 次拒单）。
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT))

import fw_news as N  # noqa: E402
from fwresearch import blockbeats as bb  # noqa: E402
from fwresearch import news_events as ne  # noqa: E402

T0 = datetime(2026, 10, 29, 0, 0, tzinfo=timezone.utc)
FIRST = "币安遭黑客攻击，损失约 63 亿美元，已暂停提现。"
REPEAT = "币安被盗事件最新进展：调查仍在进行，黑客攻击影响范围待确认。"   # 普通后续报道：仍会被分类为 security


def _item(i: int, t: datetime, text: str = REPEAT) -> dict:
    return {"source": "odaily", "id": i, "category": "all", "title": text[:30], "content": text, "link": "",
            "create_time_utc": t.isoformat(), "received_at": t.isoformat()}


def _stream(hours: int = 5 * 7 * 24, every_h: int = 6) -> list[dict]:
    """首条报道 + 之后五周每 every_h 小时一条后续报道。"""
    return [_item(0, T0, FIRST)] + [_item(k, T0 + timedelta(hours=k * every_h)) for k in range(1, hours // every_h)]


def test_constants_match_framework():
    assert N.VENUE_CLUSTER_H == bb.VENUE_CLUSTER_H == 12            # 用户设定
    assert N.VENUE_CLUSTER_CHAIN is bb.VENUE_CLUSTER_CHAIN is True  # 用户选择：连续报道都算同一件事


@pytest.mark.parametrize("text", [
    "币安：已覆盖黑客攻击损失中的 60 亿美元。",
    "币安恢复 87 个网络提现，黑客攻击后首次。",
    "Tether 冻结与币安被盗事件相关的 2 亿 USDT。",
    "黑客将从币安盗取的 ETH 兑换为 BTC。",
    "币安回购 BNB 补充储备，黑客攻击后首次。",
    "币安 8 月流入资金 157 亿美元，被指控违规。",
])
def test_followup_and_positive_reports_mint_no_venue_event(text):
    assert not [h for h in bb.classify(text) if h.target.startswith("@")]


def test_first_report_still_blocks():
    cats = {(h.target, h.category) for h in bb.classify(FIRST)}
    assert ("@binance", "security") in cats and ("@binance", "withdrawal_halt") in cats
    assert ("@binance", "security") in {(h.target, h.category) for h in bb.classify(REPEAT)}


@pytest.mark.parametrize("text,hit", [
    ("美国 SEC 起诉币安及其创始人。", True),
    ("法国监管机构对币安处以 500 万欧元罚款。", True),
    ("币安在某国被吊销牌照。", True),
    ("币安面临美国司法部诉讼。", True),
    ("当局冻结资产 2 亿美元，涉及币安。", False),          # 冻结资产不再算执法
    ("有用户指控币安客服回复慢。", False),                 # 没有执法主体的“指控”不算
])
def test_enforcement_is_tightened(text, hit):
    assert (("@binance", "enforcement") in {(h.target, h.category) for h in bb.classify(text)}) is hit


def test_venue_events_do_not_renew():
    hs = [(T0 + timedelta(hours=h), T0 + timedelta(hours=h + 24), h) for h in (0, 2, 5, 11)]
    ev = bb.venue_events(hs)
    assert len(ev) == 1 and ev[0][1] == T0 + timedelta(hours=12) and ev[0][3] == 4


def test_build_blocks_follow_ups_do_not_extend():
    items = [_item(0, T0, FIRST), _item(1, T0 + timedelta(hours=3)), _item(2, T0 + timedelta(hours=9))]
    b = {(x["target"], x["category"]): x for x in bb.build_blocks(items, T0 + timedelta(hours=10))}
    assert b[("@binance", "security")]["until_utc"] == (T0 + timedelta(hours=12)).isoformat()
    assert b[("@binance", "security")]["reports"] == 3
    assert not [x for x in bb.build_blocks(items, T0 + timedelta(hours=12, minutes=1)) if x["target"] == "@binance"]


def _blocked_hours(events: list[dict]) -> float:
    iv = sorted((N._t(e["received_utc"]), N._t(e["until_utc"])) for e in events
                if e["target"] == "@binance" and e["category"] == "security")
    tot, cur = 0.0, None
    for s, u in iv:
        if cur is None or s > cur[1]:
            if cur:
                tot += (cur[1] - cur[0]).total_seconds()
            cur = [s, u]
        else:
            cur[1] = max(cur[1], u)
    return (tot + ((cur[1] - cur[0]).total_seconds() if cur else 0)) / 3600


def test_fixed_mode_caps_each_event_at_12h(monkeypatch):
    """备选口径（VENUE_CLUSTER_CHAIN = False）：首条起 12 小时一件，满 12 小时后的报道开新窗口。"""
    monkeypatch.setattr(N, "VENUE_CLUSTER_CHAIN", False)
    monkeypatch.setattr(bb, "VENUE_CLUSTER_CHAIN", False)
    hist = ne.history(_stream(every_h=6))
    sec = [e for e in hist["events"] if e["target"] == "@binance" and e["category"] == "security"]
    assert all(N._t(e["until_utc"]) - N._t(e["received_utc"]) <= timedelta(hours=12) for e in sec)
    assert len(sec) == 70 and sum(e.get("reports", 1) for e in sec) == 140      # 每 12 小时一件，每件两条报道
    merged = [e for e in N.merge(hist["events"]) if e["target"] == "@binance" and e["category"] == "security"]
    assert len(merged) == 70


def test_old_history_files_are_capped_by_merge(monkeypatch):
    monkeypatch.setattr(N, "VENUE_CLUSTER_CHAIN", False)
    """v2.32 生成的旧事件历史：每条报道一个 24 小时事件。框架合并时按新口径处理，不用重新生成。"""
    old = [{"id": str(k), "target": "@binance", "category": "security", "bias": "bearish", "attribution": "rule",
            "received_utc": (T0 + timedelta(hours=k * 8)).isoformat(), "published_utc": (T0 + timedelta(hours=k * 8)).isoformat(),
            "until_utc": (T0 + timedelta(hours=k * 8 + 24)).isoformat()} for k in range(0, 9)]
    assert _blocked_hours(old) == 88
    new = N.merge(old)
    assert len(new) == 5 and _blocked_hours(new) == 60                    # 0、16、32、48、64 小时各开一件，各 12 小时


def test_chain_mode_blocks_a_continuous_stream_once():
    """默认口径：五周内每 6 小时一条报道 → 只算一件事，只拦首条起 12 小时。"""
    hist = ne.history(_stream(every_h=6))
    sec = [e for e in hist["events"] if e["target"] == "@binance" and e["category"] == "security"]
    assert len(sec) == 1 and _blocked_hours(sec) == 12
    assert len([e for e in N.merge(hist["events"]) if e["target"] == "@binance" and e["category"] == "security"]) == 1
    # 静默满 12 小时后的报道是新的一件
    items = _stream(hours=24, every_h=6) + [_item(99, T0 + timedelta(hours=18 + 13))]
    assert len(bb.venue_events([(T0 + timedelta(hours=h), T0 + timedelta(hours=h + 24), None)
                                for h in (0, 6, 12, 18, 31)])) == 2
    assert bb.replay(items, T0, T0 + timedelta(days=3))["venue_events"]["@binance:security"] == 2


def test_old_history_five_weeks_block_once():
    old = [{"id": str(k), "target": "@binance", "category": "security", "bias": "bearish", "attribution": "rule",
            "received_utc": (T0 + timedelta(hours=k * 7)).isoformat(), "published_utc": None,
            "until_utc": (T0 + timedelta(hours=k * 7 + 24)).isoformat()} for k in range(120)]
    new = N.merge(old)
    assert len(new) == 1 and new[0]["reports"] == 120 and _blocked_hours(new) == 12


def test_backtest_columns_follow_the_cap():
    dates = pd.Series(pd.date_range(T0, periods=72, freq="1h", tz="UTC"))
    old = [{"id": str(k), "target": "@binance", "category": "security", "bias": "bearish", "attribution": "rule",
            "received_utc": (T0 + timedelta(hours=k * 6)).isoformat(), "published_utc": None,
            "until_utc": (T0 + timedelta(hours=k * 6 + 24)).isoformat()} for k in range(0, 4)]
    cols = N.backtest_columns(dates, 3600, "ETH", "hyperliquid", N.merge(old), N.DEFAULTS)
    assert int(cols["news_venue_risk"].sum()) <= 24                          # 旧口径 42 小时，新口径 0–24 小时内两件
    assert N.guard(N.merge(old), "ETH", "hyperliquid", False, T0 + timedelta(hours=30)) is None
