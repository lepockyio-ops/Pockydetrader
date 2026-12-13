"""v2.50（全量审核 A10）：监控的行情来源跟着 freqtrade 的交易所走（Binance / OKX），并自动盯所有持仓的交易对。"""
from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "monitor"))

from binance_monitor import BinanceMonitor, MonitorConfig, load_config, open_pairs  # noqa: E402
from venues import BinanceFeed, OkxFeed, make_feed  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def mon(tmp_path, **kw):
    return BinanceMonitor(MonitorConfig(journal_path=str(tmp_path / "a.jsonl"), webhook_port=0, **kw))


class FakeFeed:
    name, label, ping_s = "okx", "fake", 0

    def __init__(self):
        self.seeded = []

    @staticmethod
    def symbol(pair):
        return OkxFeed.symbol(pair)

    def ws_specs(self, pairs):
        return [("wss://x", [])]

    def parse(self, raw, sym2coin):
        return OkxFeed().parse(raw, sym2coin)

    def seed(self, pair):
        self.seeded.append(pair)
        return {"funding": [0.0001] * 10, "bars_1m": [(60.0 * i, 100.0) for i in range(30)], "bars_15m": []}


# ------------------------------------------------------------------ 交易对代码
def test_symbols():
    assert BinanceFeed.symbol("BTC/USDT:USDT") == "BTCUSDT"
    assert OkxFeed.symbol("PANW/USDT:USDT") == "PANW-USDT-SWAP"
    with pytest.raises(ValueError):
        make_feed("bybit")


def test_okx_ws_specs_one_subscription_per_instrument():
    specs = OkxFeed().ws_specs(["BTC/USDT:USDT", "KORU/USDT:USDT"])
    assert [u for u, _ in specs] == [OkxFeed.WS_BUSINESS, OkxFeed.WS_PUBLIC]
    biz = [json.loads(m) for m in specs[0][1]]
    assert biz[1] == {"op": "subscribe", "args": [{"channel": "candle1m", "instId": "KORU-USDT-SWAP"},
                                                  {"channel": "candle15m", "instId": "KORU-USDT-SWAP"}]}
    assert {a["channel"] for m in specs[1][1] for a in json.loads(m)["args"]} == {"mark-price", "funding-rate"}


# ------------------------------------------------------------------ OKX 消息
def candle(ch, ts, c, confirm):
    return json.dumps({"arg": {"channel": ch, "instId": "BTC-USDT-SWAP"},
                       "data": [[str(ts), "1", str(c * 1.01), str(c * 0.99), str(c), "1", "1", "1", confirm]]})


def test_okx_messages_drive_engine(tmp_path):
    m = mon(tmp_path, venue="okx", pairs=("BTC/USDT:USDT",))
    assert m.venue == "okx" and m.sym2coin == {"BTC-USDT-SWAP": "BTC"}
    m.on_message(candle("candle1m", 60_000, 100.0, "0"))           # 未收盘：只更新最新价
    st = m.engine.stats["BTC"]
    assert st.last_price == 100.0
    n = len(getattr(st, "closes_1m", []) or [])
    m.on_message(candle("candle1m", 60_000, 101.0, "1"))
    assert st.last_price == 101.0
    m.on_message(json.dumps({"arg": {"channel": "mark-price", "instId": "BTC-USDT-SWAP"},
                             "data": [{"instId": "BTC-USDT-SWAP", "markPx": "102.5", "ts": "1"}]}))
    assert m.mark["BTC"]["p"] == 102.5 and st.last_price == 102.5
    m.on_message("pong")
    m.on_message(json.dumps({"event": "subscribe", "arg": {"channel": "candle1m", "instId": "BTC-USDT-SWAP"}}))
    m.on_message(json.dumps({"event": "error", "code": "60018", "msg": "doesn't exist"}))


def test_okx_funding_settlement_recorded(tmp_path):
    m = mon(tmp_path, venue="okx", pairs=("BTC/USDT:USDT",))
    seen = []
    m.engine.on_funding = lambda coin, rate, ts=None: seen.append((coin, rate)) or []

    def fr(t, r):
        return json.dumps({"arg": {"channel": "funding-rate", "instId": "BTC-USDT-SWAP"},
                           "data": [{"fundingTime": str(t), "fundingRate": str(r)}]})
    m.on_message(fr(1000, 0.0001))
    m.on_message(fr(1000, 0.0002))                                  # 同一期内费率更新：不算结算
    assert seen == []
    m.on_message(fr(2000, 0.0005))                                  # 下一期：上一期按最后的 0.0002 结算
    assert seen == [("BTC", 0.0002)]


def test_binance_messages_still_work(tmp_path):
    m = mon(tmp_path, venue="binance", pairs=("SOL/USDT:USDT",))
    m.on_message(json.dumps({"data": {"e": "markPriceUpdate", "s": "SOLUSDT", "p": "150.5", "T": 1, "r": "0.0001"}}))
    assert m.mark["SOL"]["p"] == 150.5 and m.mark["SOL"]["r"] == 0.0001


# ------------------------------------------------------------------ 跟着持仓和交易所走
def test_sync_pairs_follows_positions(tmp_path):
    m = mon(tmp_path, venue="okx", pairs=("BTC/USDT:USDT",))
    m.feed = FakeFeed()
    m._set_pairs(m.pairs)
    trades = [{"pair": "KORU/USDT:USDT", "is_open": True}, {"pair": "PANW/USDT:USDT", "is_open": True},
              {"pair": "ETH/USDT:USDT", "is_open": False}]
    assert open_pairs(trades) == ["KORU/USDT:USDT", "PANW/USDT:USDT"]
    gen = m._ws_gen
    assert m.sync_pairs(trades) is True
    assert m.pairs == ["BTC/USDT:USDT", "KORU/USDT:USDT", "PANW/USDT:USDT"] and "KORU" in m.coins
    assert m.feed.seeded == ["KORU/USDT:USDT", "PANW/USDT:USDT"] and m._ws_gen == gen + 1
    assert m.sync_pairs(trades) is False                             # 没变化：不重连
    assert m.sync_pairs([]) is True and m.pairs == ["BTC/USDT:USDT"]     # 平仓后不再盯（配置里的照常）
    off = mon(tmp_path, venue="okx", pairs=("BTC/USDT:USDT",), follow_positions=False)
    assert off.sync_pairs(trades) is False


def test_sync_venue_auto(tmp_path):
    m = mon(tmp_path, pairs=("BTC/USDT:USDT",))
    assert m.venue == "binance" and isinstance(m.feed, BinanceFeed)
    m.seed = lambda pairs=None: None
    assert m.sync_venue("binance") is False
    assert m.sync_venue("okx") is True and m.venue == "okx" and m.sym2coin == {"BTC-USDT-SWAP": "BTC"}
    assert m.sync_venue("hyperliquid") is False and m.venue == "okx"
    assert any(r.get("where") == "venue" for r in m.journal.read())
    fixed = mon(tmp_path, venue="binance")
    assert fixed.sync_venue("okx") is False                          # 写死 venue 时不跟


def test_bad_venue_rejected(tmp_path):
    with pytest.raises(ValueError):
        mon(tmp_path, venue="bybit")


def test_example_config_defaults():
    cfg = load_config(os.path.join(ROOT, "monitor", "monitor.example.toml"))
    assert cfg.venue == "auto" and cfg.follow_positions is True
