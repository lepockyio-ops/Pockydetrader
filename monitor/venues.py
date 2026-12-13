"""v2.50（全量审核 A10）：监控的行情来源跟着交易所走。每个交易所一个只读行情适配器，全部是公开接口，不需要密钥。

适配器把交易所的原始消息统一成三种事件，交给监控主体：
  ("price", coin, px)                                    最新价（K 线未收盘时的收盘价）
  ("bar", coin, "1m" | "15m", t_sec, high, low, close)   已收盘的 K 线
  ("mark", coin, mark_px, next_funding_ms, rate)         标记价与当期资金费率（下一次结算时间变大 = 上一期刚结算）

支持（用户决定 2026-12-13）：Binance USDⓈ-M、OKX 永续。参考价（ref_deviation）取另一家交易所的最新价。
接口格式按 2026-12-13 读到的官方公开接口核对（OKX REST 已实测；WebSocket 频道名按官方文档）。
"""
from __future__ import annotations

import json

import requests

BINANCE_FAPI = "https://fapi.binance.com"
OKX_REST = "https://www.okx.com"


def coin_of(pair: str) -> str:
    return pair.split("/")[0]


class BinanceFeed:
    name = "binance"
    label = "Binance USDⓈ-M"
    ping_s = 0                                               # Binance 用协议层 ping，不需要文本 ping

    def __init__(self, ws_base: str = "wss://fstream.binance.com/market/stream", rest_base: str = BINANCE_FAPI):
        self.ws_base, self.rest_base = ws_base, rest_base

    @staticmethod
    def symbol(pair: str) -> str:
        """BTC/USDT:USDT → BTCUSDT"""
        base, rest = pair.split("/")
        return base + rest.split(":")[0]

    def ws_specs(self, pairs) -> list[tuple[str, list[str]]]:
        """[(WebSocket 地址, 连接后要发送的订阅消息列表)]。Binance 用组合流地址，不需要订阅消息。"""
        streams = []
        for p in pairs:
            s = self.symbol(p).lower()
            streams += [f"{s}@kline_1m", f"{s}@kline_15m", f"{s}@markPrice@1s"]
        return [(f"{self.ws_base}?streams=" + "/".join(streams), [])] if streams else []

    def parse(self, raw: str, sym2coin: dict) -> list[tuple]:
        msg = json.loads(raw)
        d = msg.get("data", msg)
        if not isinstance(d, dict):
            return []
        coin = sym2coin.get(str(d.get("s", "")).upper())
        if not coin:
            return []
        ev = d.get("e")
        if ev == "kline":
            k = d["k"]
            out = [("price", coin, float(k["c"]))]
            if k.get("x") and k.get("i") in ("1m", "15m"):
                out.append(("bar", coin, k["i"], int(k["t"]) / 1000, float(k["h"]), float(k["l"]), float(k["c"])))
            return out
        if ev == "markPriceUpdate":
            return [("mark", coin, float(d["p"]), int(d.get("T") or 0), float(d.get("r") or 0))]
        return []

    def seed(self, pair: str) -> dict:
        """启动 / 新增交易对时的预热数据：{"funding": [...旧→新], "bars_1m": [(t, c)], "bars_15m": [(t, h, l, c)]}（都不含未收盘的）。"""
        sym = self.symbol(pair)
        fr = requests.get(f"{self.rest_base}/fapi/v1/fundingRate", params={"symbol": sym, "limit": 90}, timeout=10).json()
        k1 = requests.get(f"{self.rest_base}/fapi/v1/klines", params={"symbol": sym, "interval": "1m", "limit": 1500},
                          timeout=15).json()
        k15 = requests.get(f"{self.rest_base}/fapi/v1/klines", params={"symbol": sym, "interval": "15m", "limit": 20},
                           timeout=15).json()
        return {"funding": [float(x["fundingRate"]) for x in fr],
                "bars_1m": [(b[0] / 1000, float(b[4])) for b in k1[:-1]],
                "bars_15m": [(b[0] / 1000, float(b[2]), float(b[3]), float(b[4])) for b in k15[:-1]]}

    def last_price(self, pair: str) -> float:
        r = requests.get(f"{self.rest_base}/fapi/v1/ticker/price", params={"symbol": self.symbol(pair)}, timeout=10)
        return float(r.json()["price"])


class OkxFeed:
    name = "okx"
    label = "OKX 永续"
    ping_s = 20                                              # OKX：30 秒没有数据会断开，按官方建议定时发文本 "ping"
    WS_PUBLIC = "wss://ws.okx.com:8443/ws/v5/public"         # mark-price、funding-rate
    WS_BUSINESS = "wss://ws.okx.com:8443/ws/v5/business"     # candle1m、candle15m（K 线频道在 business 地址）

    def __init__(self, rest_base: str = OKX_REST):
        self.rest_base = rest_base

    @staticmethod
    def symbol(pair: str) -> str:
        """BTC/USDT:USDT → BTC-USDT-SWAP"""
        base, rest = pair.split("/")
        return f"{base}-{rest.split(':')[0]}-SWAP"

    def ws_specs(self, pairs) -> list[tuple[str, list[str]]]:
        """每个合约单独发一条订阅：某个合约在 OKX 不存在时只有它那一条报错，不影响其他合约。"""
        ids = [self.symbol(p) for p in pairs]
        if not ids:
            return []
        sub = lambda chans, i: json.dumps({"op": "subscribe", "args": [{"channel": c, "instId": i} for c in chans]})  # noqa: E731
        return [(self.WS_BUSINESS, [sub(("candle1m", "candle15m"), i) for i in ids]),
                (self.WS_PUBLIC, [sub(("mark-price", "funding-rate"), i) for i in ids])]

    def parse(self, raw: str, sym2coin: dict) -> list[tuple]:
        if raw == "pong":
            return []
        msg = json.loads(raw)
        arg, data = msg.get("arg") or {}, msg.get("data")
        if not data or "event" in msg:
            return []
        coin = sym2coin.get(str(arg.get("instId", "")).upper())
        if not coin:
            return []
        ch, out = arg.get("channel"), []
        if ch in ("candle1m", "candle15m"):
            iv = ch[len("candle"):]
            for c in data:                                   # [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
                out.append(("price", coin, float(c[4])))
                if str(c[8]) == "1":
                    out.append(("bar", coin, iv, int(c[0]) / 1000, float(c[2]), float(c[3]), float(c[4])))
        elif ch == "mark-price":
            out += [("mark", coin, float(d["markPx"]), None, None) for d in data]
        elif ch == "funding-rate":
            # fundingTime = 本期结算时间；它变大时，上一期的 fundingRate 刚结算
            out += [("mark", coin, None, int(d.get("fundingTime") or 0), float(d.get("fundingRate") or 0)) for d in data]
        return out

    def _candles(self, inst: str, bar: str, n: int) -> list[list]:
        """最近 n 根已收盘 K 线（旧→新）。/market/candles 每页最多 300 根，按 after 往前翻页。"""
        out, after = [], None
        while len(out) < n:
            params = {"instId": inst, "bar": bar, "limit": 300}
            if after:
                params["after"] = after
            page = requests.get(f"{self.rest_base}/api/v5/market/candles", params=params, timeout=15).json().get("data") or []
            if not page:
                break
            out += [c for c in page if str(c[8]) == "1"]
            after = page[-1][0]
            if len(page) < 300:
                break
        return sorted(out, key=lambda c: int(c[0]))[-n:]

    def seed(self, pair: str) -> dict:
        inst = self.symbol(pair)
        fr = requests.get(f"{self.rest_base}/api/v5/public/funding-rate-history", params={"instId": inst, "limit": 90},
                          timeout=10).json().get("data") or []
        k1, k15 = self._candles(inst, "1m", 1500), self._candles(inst, "15m", 19)
        return {"funding": [float(x["fundingRate"]) for x in reversed(fr)],
                "bars_1m": [(int(c[0]) / 1000, float(c[4])) for c in k1],
                "bars_15m": [(int(c[0]) / 1000, float(c[2]), float(c[3]), float(c[4])) for c in k15]}

    def last_price(self, pair: str) -> float:
        r = requests.get(f"{self.rest_base}/api/v5/market/ticker", params={"instId": self.symbol(pair)}, timeout=10)
        return float(r.json()["data"][0]["last"])


FEEDS = {"binance": BinanceFeed, "okx": OkxFeed}
REFERENCE = {"binance": "okx", "okx": "binance"}            # 参考价取另一家


def make_feed(name: str, ws_base: str | None = None, rest_base: str | None = None):
    if name not in FEEDS:
        raise ValueError(f"监控暂不支持交易所 {name!r}（支持：{', '.join(FEEDS)}）")
    if name == "binance":
        return BinanceFeed(*(x for x in (ws_base, rest_base) if x)) if ws_base or rest_base else BinanceFeed()
    return OkxFeed()
