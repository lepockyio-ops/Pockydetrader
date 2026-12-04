"""新闻事件（v2.22）：把快讯分类成带方向倾向的事件，写进事件文件。只依赖标准库。

v2.21 及以前新闻只用来拦截新开仓；v2.22 起新闻既是“按方向的守卫”，也是交给策略的**信号数据**：
- 框架把事件作为数据列交给策略（news_bias、news_category …，见 user_data/strategies/fw_news.py），
  是否交易、做多还是做空、止损放哪里都由策略决定；框架不内置“被盗 → 开空”之类的规则。
- 守卫按方向：利空事件只拦做多、放行做空；利好事件只拦做空；交易所级事件（@binance 等）拦该交易所的全部新开仓。

事件文件（news_events.json，由 EQN 事件触发进程写，见 fwresearch/eqn.py）：
  {"generated_at", "ok", "sources": {来源: {"ok", ...}}, "rules", "events": [事件, ...]}
事件：
  id（稳定编号）、target（币种代码或 "@交易所"）、category、bias（bearish / bullish）、attribution（rule / tag）、
  received_utc（我们第一次收到的时间）、published_utc（新闻自带时间）、latency_s、until_utc（守卫截止）、
  source（第一次报道的来源）、sources（之后报道同一事件的来源）、channel、title、url。

两种归属方式（attribution）：
- rule：沿用 blockbeats.classify 的规则（币种必须是主语等），只认 BTC / ETH / SOL / BNB / HYPE 与交易所；
- tag：EQN 给的币种标签（coins）+ 同一句里有风险词（或 EQN 公告摘要类型是 listing / delisting）。
  这是“某 DeFi 项目被盗 → 该项目代币”的来源；标签可能把损失币种、相关币种也标上，所以主流币和稳定币不按标签归属，
  一条新闻标了超过 max_tags 个币时不按标签归属（示例值）。策略可以只用 rule，或对 tag 归属另设更严条件。
所有类别、时长与阈值都是示例值，未经数据验证。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fwresearch import blockbeats as bb

# 类别 → 方向倾向。与 user_data/strategies/fw_news.py 的 BIAS 必须一致（测试检查）
BIAS = {"security": "bearish", "delisting": "bearish", "enforcement": "bearish", "withdrawal_halt": "bearish",
        "depeg": "bearish", "outage": "bearish", "unlock": "bearish", "listing": "bullish"}
LISTING = (r"(?i)will list|to list|(?<!de)listing of|(?<!de)lists\b|launch(es|ed)?\s.{0,30}perpetual|"
           r"上线.{0,12}(永续|合约|现货|交易)|(新增|开放).{0,12}永续|上新")
LISTING_HOURS = 6                                   # 示例值
TAG_CATEGORIES = ("security", "delisting", "depeg", "unlock", "listing")
# 不按标签归属的代码：主流币由 rule 处理（避免“协议被盗损失 800 ETH”把 ETH 归为被盗）；稳定币与法币没有可交易的合约
TAG_EXCLUDE = set(bb.COINS) | {"USDT", "USDC", "USD", "FDUSD", "DAI", "USD1", "USDE", "TUSD", "PYUSD", "EUR", "TRY"}
MAX_TAGS = 2                                        # 示例值
MERGE_MIN = 30                                      # 同一（目标, 类别）多少分钟内的报道算同一事件（示例值）
KEEP_HOURS = 48
RULES = "fwresearch/news_events.py v2.22（rule = blockbeats.classify；tag = EQN 币种标签 + 风险词；类别与时长均为示例值）"


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat()


def _parse(s) -> datetime | None:
    if not s:
        return None
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def event_id(target: str, category: str, received: datetime) -> str:
    return hashlib.sha1(f"{target}|{category}|{_iso(received)}".encode()).hexdigest()[:10]


def tag_categories(text: str, ai_type: str | None = None) -> set[str]:
    """按标签归属时用的类别：逐句找风险词（沿用 blockbeats 的整条 / 逐句排除规则）。"""
    cats: set[str] = set()
    if ai_type in ("listing", "delisting"):
        cats.add(ai_type)
    body = bb.body_text(text or "")
    if not body or bb.is_digest(body) or re.search(bb.EXCLUDE_DOC, body):
        return cats
    for sent in re.split(bb._SENT_SPLIT, body):
        if not sent.strip() or re.search(bb.EXCLUDE_SENT, sent):
            continue
        for c in TAG_CATEGORIES:
            pat = LISTING if c == "listing" else bb.CATEGORIES[c][0]
            if re.search(pat, sent):
                cats.add(c)
    if "delisting" in cats:
        cats.discard("listing")                     # “下架”句子里的 list 不算上新
    return cats


def hours_for(category: str) -> int:
    return LISTING_HOURS if category == "listing" else bb.CATEGORIES[category][1]


def events_for_item(item: dict, max_tags: int = MAX_TAGS) -> list[dict]:
    """一条已归一化的快讯（blockbeats.normalize / eqn.normalize_*）→ 事件列表（尚未合并）。"""
    text = item.get("content") or item.get("title") or ""
    received = _parse(item.get("received_at")) or datetime.now(timezone.utc)
    published = _parse(item.get("create_time_utc"))
    start = published or received
    found: dict[tuple[str, str], str] = {}
    for h in bb.classify(text):
        found[(h.target, h.category)] = "rule"
    tags = [str(c).upper().lstrip("$") for c in (item.get("coins") or []) if c]
    tags = [c for c in dict.fromkeys(tags) if c not in TAG_EXCLUDE]
    if tags and len(tags) <= max_tags:
        for c in tag_categories(text, item.get("ai_type")):
            for coin in tags:
                found.setdefault((coin, c), "tag")
    out = []
    for (target, cat), how in sorted(found.items()):
        if cat not in BIAS:
            continue
        until = start + timedelta(hours=hours_for(cat))
        out.append({"id": event_id(target, cat, received), "target": target, "category": cat, "bias": BIAS[cat],
                    "attribution": how, "received_utc": _iso(received), "published_utc": _iso(published) if published else None,
                    "latency_s": round((received - published).total_seconds(), 1) if published else None,
                    "until_utc": _iso(until), "source": item.get("source", ""), "sources": [item.get("source", "")],
                    "channel": item.get("category") or "", "title": (item.get("title") or text)[:200],
                    "url": item.get("link") or ""})
    return out


class EventStore:
    """事件文件：合并同一事件（同一目标与类别、MERGE_MIN 分钟内）、保留 KEEP_HOURS 小时、原子写入。"""

    def __init__(self, path: str | Path, merge_min: float = MERGE_MIN, keep_hours: float = KEEP_HOURS):
        self.path = Path(path)
        self.merge = timedelta(minutes=merge_min)
        self.keep = timedelta(hours=keep_hours)
        try:
            self.events: list[dict] = json.loads(self.path.read_text("utf-8")).get("events", [])
        except (OSError, ValueError, AttributeError):
            self.events = []

    def add(self, events: list[dict]) -> list[dict]:
        """返回真正新增的事件（合并进已有事件的不算新增，只补 sources 与更晚的 until）。"""
        new = []
        for e in events:
            r = _parse(e["received_utc"])
            same = next((x for x in self.events if x["target"] == e["target"] and x["category"] == e["category"]
                         and abs(_parse(x["received_utc"]) - r) <= self.merge), None)
            if same:
                for s in e.get("sources") or []:
                    if s and s not in same.setdefault("sources", []):
                        same["sources"].append(s)
                if e["until_utc"] > same["until_utc"]:
                    same["until_utc"] = e["until_utc"]
                if same.get("attribution") == "tag" and e.get("attribution") == "rule":
                    same["attribution"] = "rule"
                continue
            self.events.append(dict(e))
            new.append(e)
        return new

    def write(self, now: datetime, sources: dict, ok: bool | None = None) -> None:
        cutoff = _iso(now - self.keep)
        self.events = [e for e in self.events if e["received_utc"] >= cutoff]
        data = {"generated_at": _iso(now), "ok": any(v.get("ok") for v in sources.values()) if ok is None else ok,
                "sources": sources, "rules": RULES, "events": sorted(self.events, key=lambda e: e["received_utc"])}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, self.path)


def history(items, since: datetime | None = None, until: datetime | None = None, max_tags: int = MAX_TAGS) -> dict:
    """研究用：存档（含回填）→ 事件历史文件，回测时框架按它生成新闻列与守卫（S03_NEWS_EVENTS_HISTORY）。
    received_utc 用存档的收到时间；回填数据的收到时间就是发布时间（偏乐观，回测另加 backtest_latency_s）。"""
    store = EventStore(Path(os.devnull), keep_hours=10 ** 6)
    store.events = []
    srcs: dict[str, int] = {}
    seen: set = set()
    backfilled = False
    lo = hi = None
    for i in sorted(items, key=lambda x: x.get("received_at") or ""):
        r = _parse(i.get("received_at"))
        if r is None or (since and r < since) or (until and r >= until):
            continue
        k = (i.get("source", "blockbeats"), i.get("id"))
        if k in seen:
            continue
        seen.add(k)
        backfilled |= bool(i.get("backfill"))
        srcs[k[0]] = srcs.get(k[0], 0) + 1
        lo, hi = min(lo or r, r), max(hi or r, r)
        store.add(events_for_item(i, max_tags))
    return {"generated_at": _iso(datetime.now(timezone.utc)), "rules": RULES,
            "coverage": {"since": _iso(since or lo) if (since or lo) else None, "until": _iso(until or hi) if (until or hi) else None,
                         "items_by_source": srcs, "contains_backfill": backfilled},
            "events": sorted(store.events, key=lambda e: e["received_utc"])}


# ======================================================================== 影子账本复盘
HORIZONS_S = (900, 3600, 4 * 3600, 24 * 3600)


def shadow_report(ledger: str | Path, data_dir: str | Path, timeframe: str = "5m", horizons=HORIZONS_S) -> dict:
    """实盘影子账本（框架在 fw_news.live_orders = false 时写的“本该开的新闻单”）→ 事后表现。
    每条按记录的下单价与计划止损，用本地 K 线（freqtrade 下载的 <交易对>-<周期>-futures.feather）计算：
    各时长后的 R（不扣手续费、滑点、资金费，不考虑能否成交）与“先触及止损”的比例。只是描述，不是策略验证。"""
    import pandas as pd

    rows = []
    for line in Path(ledger).read_text("utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    out, cache = [], {}
    for r in rows:
        pair, rate, stop = r.get("pair"), float(r.get("rate") or 0), float(r.get("stop") or 0)
        t = _parse(r.get("time"))
        if not pair or rate <= 0 or stop <= 0 or t is None:
            continue
        f = Path(data_dir) / (pair.replace("/", "_").replace(":", "_") + f"-{timeframe}-futures.feather")
        if f not in cache:
            cache[f] = pd.read_feather(f) if f.exists() else None
        df = cache[f]
        rec = {"time": r["time"], "pair": pair, "side": r.get("side"), "category": (r.get("event") or {}).get("category"),
               "attribution": (r.get("event") or {}).get("attribution"), "data": f.exists()}
        if df is not None:
            d = pd.to_datetime(df["date"], utc=True)
            after = df[d >= pd.Timestamp(t).floor(timeframe.replace("m", "min"))]
            short = r.get("side") == "short"
            risk = abs(rate - stop)
            hit = None
            for _, row in after.iterrows():
                if (short and row["high"] >= stop) or (not short and row["low"] <= stop):
                    hit = pd.Timestamp(row["date"]).tz_convert("UTC") if pd.Timestamp(row["date"]).tzinfo else pd.Timestamp(row["date"], tz="UTC")
                    break
            for h in horizons:
                w = after[pd.to_datetime(after["date"], utc=True) <= pd.Timestamp(t) + pd.Timedelta(seconds=h)]
                if w.empty or pd.to_datetime(w["date"], utc=True).iloc[-1] < pd.Timestamp(t) + pd.Timedelta(seconds=h) - pd.Timedelta(timeframe.replace("m", "min")):
                    rec[f"R_{h}s"] = None
                    continue
                px = float(w["close"].iloc[-1])
                rec[f"R_{h}s"] = round(((rate - px) if short else (px - rate)) / risk, 3)
            rec["stop_hit_s"] = round((hit - pd.Timestamp(t)).total_seconds()) if hit is not None else None
        out.append(rec)
    summ = {}
    for h in horizons:
        v = [x[f"R_{h}s"] for x in out if x.get(f"R_{h}s") is not None]
        summ[f"R_{h}s"] = {"n": len(v), "mean": round(sum(v) / len(v), 3) if v else None}
    hits = [x for x in out if x.get("data")]
    return {"n": len(out), "with_data": len(hits),
            "stop_hit_within_24h": sum(1 for x in hits if x.get("stop_hit_s") is not None and x["stop_hit_s"] <= 86400),
            "summary": summ, "rows": out,
            "note": "影子记录：不扣成本、不考虑成交与流动性；样本少时只能看个别案例，不能据此判断有没有优势"}
