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
- rule：沿用 news_rules.classify 的规则（币种必须是主语等），只认 BTC / ETH / SOL / BNB / HYPE 与交易所；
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

from fwresearch import news_rules as nr

# 类别 → 方向倾向。与 user_data/strategies/fw_news.py 的 BIAS 必须一致（测试检查）
BIAS = {"security": "bearish", "delisting": "bearish", "enforcement": "bearish", "withdrawal_halt": "bearish",
        "depeg": "bearish", "outage": "bearish", "unlock": "bearish", "listing": "bullish", "macro": "neutral"}
LISTING = (r"(?i)will list|to list|(?<!de)listing of|(?<!de)lists\b|launch(es|ed)?\s.{0,30}perpetual|"
           r"上线.{0,12}(永续|合约|现货|交易)|(新增|开放).{0,12}永续|上新")
LISTING_HOURS = 6                                   # 示例值
TAG_CATEGORIES = ("security", "delisting", "depeg", "unlock", "listing")
# 不按标签归属的代码：主流币由 rule 处理（避免“协议被盗损失 800 ETH”把 ETH 归为被盗）；稳定币与法币没有可交易的合约
TAG_EXCLUDE = set(nr.COINS) | {"USDT", "USDC", "USD", "FDUSD", "DAI", "USD1", "USDE", "TUSD", "PYUSD", "EUR", "TRY"}
MAX_TAGS = 2                                        # 示例值
MERGE_MIN = 30                                      # 同一（目标, 类别）多少分钟内的报道算同一事件（示例值）
KEEP_HOURS = 48
RULES = ("fwresearch/news_events.py v2.33（rule = news_rules.classify；tag = EQN 币种标签 + 风险词；"
         "交易所级事件按件合并（连续报道算一件）、最多 12 小时（用户设定）；其余类别与时长均为示例值）")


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


def same_macro(x: dict, e: dict) -> bool:
    """同一宏观事件：发布时间相差 15 分钟以内；或 e 是“已公布”的报道、在 x 之后 6 小时以内（数据公布后几小时的回顾报道，
    实测 Odaily 有这种情况，不再开新的守卫窗口）。"""
    xs, es = _parse(x.get("scheduled_utc")), _parse(e.get("scheduled_utc"))
    if xs is None or es is None:
        return False
    return abs(xs - es) <= timedelta(minutes=15) or (e.get("attribution") == "released" and timedelta(0) <= es - xs <= timedelta(hours=6))


def event_id(target: str, category: str, received: datetime) -> str:
    return hashlib.sha1(f"{target}|{category}|{_iso(received)}".encode()).hexdigest()[:10]


def tag_categories(text: str, ai_type: str | None = None) -> set[str]:
    """按标签归属时用的类别：逐句找风险词（沿用 news_rules 的整条 / 逐句排除规则）。"""
    cats: set[str] = set()
    if ai_type in ("listing", "delisting"):
        cats.add(ai_type)
    body = nr.body_text(text or "")
    if not body or nr.is_digest(body) or re.search(nr.EXCLUDE_DOC, body):
        return cats
    for sent in re.split(nr._SENT_SPLIT, body):
        if not sent.strip() or re.search(nr.EXCLUDE_SENT, sent):
            continue
        for c in TAG_CATEGORIES:
            pat = LISTING if c == "listing" else nr.CATEGORIES[c][0]
            if re.search(pat, sent):
                cats.add(c)
    if "delisting" in cats:
        cats.discard("listing")                     # “下架”句子里的 list 不算上新
    return cats


def hours_for(category: str) -> int:
    return LISTING_HOURS if category == "listing" else nr.CATEGORIES[category][1]


def events_for_item(item: dict, max_tags: int = MAX_TAGS) -> list[dict]:
    """一条已归一化的快讯（news_rules.normalize / eqn.normalize_*）→ 事件列表（尚未合并）。"""
    text = item.get("content") or item.get("title") or ""
    received = _parse(item.get("received_at")) or datetime.now(timezone.utc)
    published = _parse(item.get("create_time_utc"))
    start = published or received
    found: dict[tuple[str, str], str] = {}
    for h in nr.classify(text):
        found[(h.target, h.category)] = "rule"
    tags = [str(c).upper().lstrip("$") for c in (item.get("coins") or []) if c]
    tags = [c for c in dict.fromkeys(tags) if c not in TAG_EXCLUDE]
    if tags and len(tags) <= max_tags:
        for c in tag_categories(text, item.get("ai_type")):
            for coin in tags:
                found.setdefault((coin, c), "tag")
    out = macro_events_for_item(item)                   # v2.25：宏观数据发布（全局，按方向不分）
    for (target, cat), how in sorted(found.items()):
        if cat not in BIAS or cat == "macro":
            continue
        until = start + timedelta(hours=hours_for(cat))
        if target.startswith("@"):
            until = nr.venue_cap(start, until)          # v2.33：交易所级事件最多 VENUE_CLUSTER_H 小时
        out.append({"id": event_id(target, cat, received), "target": target, "category": cat, "bias": BIAS[cat],
                    "attribution": how, "received_utc": _iso(received), "published_utc": _iso(published) if published else None,
                    "latency_s": round((received - published).total_seconds(), 1) if published else None,
                    "until_utc": _iso(until), "source": item.get("source", ""), "sources": [item.get("source", "")],
                    "channel": item.get("category") or "", "title": (item.get("title") or text)[:200],
                    "url": item.get("link") or ""})
    return out


class EventStore:
    """事件文件：合并同一事件（同一目标与类别、MERGE_MIN 分钟内）、保留 KEEP_HOURS 小时、原子写入。
    v2.33：交易所级事件（"@交易所"）按“件”合并（news_rules.same_venue_event），后续报道只记 reports / last_report_utc，不延长守卫。"""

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
            venue = e["target"].startswith("@") and not e.get("scheduled_utc")
            same = next((x for x in self.events if x["target"] == e["target"] and x["category"] == e["category"]
                         and (same_macro(x, e) if e.get("scheduled_utc") and x.get("scheduled_utc")
                              else self._same_venue(x, r) if venue
                              else abs(_parse(x["received_utc"]) - r) <= self.merge)), None)
            if same and venue:                          # v2.33：交易所级后续报道只计数，不延长守卫
                for s in e.get("sources") or []:
                    if s and s not in same.setdefault("sources", []):
                        same["sources"].append(s)
                same["reports"] = int(same.get("reports") or 1) + 1
                same["last_report_utc"] = max(same.get("last_report_utc") or same["received_utc"], e["received_utc"])
                continue
            if same:
                for s in e.get("sources") or []:
                    if s and s not in same.setdefault("sources", []):
                        same["sources"].append(s)
                if e["until_utc"] > same["until_utc"]:
                    same["until_utc"] = e["until_utc"]
                if same.get("attribution") == "tag" and e.get("attribution") == "rule":
                    same["attribution"] = "rule"
                if same.get("attribution") == "scheduled" and e.get("attribution") == "released":
                    same.update(attribution="released", released_utc=e["received_utc"])   # 预告之后又确认已公布
                continue
            self.events.append(dict(e))
            new.append(e)
        return new

    @staticmethod
    def _same_venue(x: dict, r: datetime) -> bool:
        head = _parse(x["received_utc"])
        last = _parse(x.get("last_report_utc")) or head
        return nr.same_venue_event(head, last, r) or abs(head - r) <= timedelta(minutes=MERGE_MIN)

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


# ======================================================================== 宏观数据发布（v2.25：事件守卫并入新闻）
# 快讯里提到“某项数据将于某时公布”（预告）或“某项数据已公布”（确认），就生成全局宏观事件（target = "*:<类别>"，
# bias = neutral）。框架在“发布时间前 macro_before_min 到后 macro_after_min”内拒绝一切新开仓（fw_news 设置，示例值）。
# 规则是关键词 + 时间表达式，未经回放验证；解析不出时间的预告不生成事件（宁可漏，不乱拦）。
from zoneinfo import ZoneInfo  # noqa: E402

CN_TZ_INFO = ZoneInfo("Asia/Shanghai")
ET_TZ = ZoneInfo("America/New_York")
MACRO_KINDS = {
    "CPI": r"(?i)(?<![A-Za-z])CPI(?![A-Za-z])|消费者物价指数|消费价格指数",
    "PPI": r"(?i)(?<![A-Za-z])PPI(?![A-Za-z])|生产者物价指数|生产价格指数",
    "NFP": r"(?i)非农|nonfarm|non-farm|就业报告|失业率|Employment Situation|unemployment rate",
    "FOMC": r"(?i)(?<![A-Za-z])FOMC(?![A-Za-z])|议息|利率决议|rate decision|interest rate decision|联储.{0,6}(决议|决定)|点阵图|(维持|上调|下调).{0,6}利率|(holds?|raises?|cuts?) (interest )?rates?",
    "PCE": r"(?i)(?<![A-Za-z])PCE(?![A-Za-z])|个人消费支出",
    "GDP": r"(?i)(?<![A-Za-z])GDP(?![A-Za-z])|国内生产总值",
    "POWELL": r"(?i)鲍威尔.{0,8}(讲话|发表|演讲|证词|记者会|新闻发布会)|Powell.{0,20}(speak|speech|testif|press conference)",
}
MACRO_US = r"(?i)美国|美联储|联储|(?<![A-Za-z])US(?![A-Za-z])|(?<![A-Za-z])U\.S\.|Fed(?![A-Za-z])|鲍威尔|Powell"
SCHEDULE = r"(?i)将于|次日|将在|即将|预计.{0,6}公布|今晚|今日|今天|明日|明天|明晚|本周|周[一二三四五六日天]|星期[一二三四五六日天]|will be (released|announced|published)|scheduled|due (at|on)|upcoming|关注|前瞻|日程|看点"
RELEASED = (r"(?i)(录得|公布的数据显示|发布的数据显示|数据显示|报告显示|data showed|came in at|was reported at).{0,60}\d"
            r"|(美联储|联储|FOMC|Fed(?![A-Za-z])).{0,8}(宣布|决定)?.{0,4}(维持|上调|下调|加息|降息).{0,12}(利率|基点|bp)"
            r"|Fed(?![A-Za-z]).{0,10}(holds?|raises?|cuts?) (interest )?rates?"
            r"|-?\d+(\.\d+)?\s*(%|万人|万个|个基点).{0,30}(前值|预期|prior|expected|forecast)")
# 评论、预测、概率、“公布前”等不算“已公布”（实测：Odaily 2026-11-29 至 12-05 的 1500 条快讯里，这类评论是主要误报来源）
NOT_RELEASED = r"(?i)概率|押注|定价|FedWatch|美联储观察|掉期|OIS|展望|预计.{0,6}(将|会)|可能|或将|应在|应该|如果|若|公布前|发布前|之前|前瞻|probability|odds|expect(s|ed) (to|the)|could|would|should"
_WD = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_T_CN = (r"(?:(\d{1,2})\s*月\s*(\d{1,2})\s*日)?\s*(?:[（(]?(?:周|星期)([一二三四五六日天])[)）]?)?\s*"
         r"(凌晨|早上|上午|中午|下午|晚上|晚间|今晚|明晚)?\s*(\d{1,2})\s*[:：点]\s*(\d{1,2})?\s*(?:分)?")
_T_EN = r"(?i)(\d{1,2}):(\d{2})\s*(a\.?m\.?|p\.?m\.?)?\s*(ET|EST|EDT|UTC|GMT)\b"


def _resolve_cn(m, sent: str, ref: datetime) -> datetime | None:
    mon, day, wd, part, hh, mm = m.groups()
    h, mi = int(hh), int(mm or 0)
    if h > 24 or mi > 59:
        return None
    if part in ("下午", "晚上", "晚间", "今晚", "明晚") and h < 12:
        h += 12
    if h == 24:
        h = 0
    loc = ref.astimezone(CN_TZ_INFO)
    if mon and day:
        try:
            d = loc.replace(month=int(mon), day=int(day), hour=h, minute=mi, second=0, microsecond=0)
        except ValueError:
            return None
        if d < loc - timedelta(days=180):
            d = d.replace(year=d.year + 1)
        return d
    base = loc.replace(hour=h, minute=mi, second=0, microsecond=0)
    if wd is not None:
        delta = (_WD[wd] - loc.weekday()) % 7
        d = base + timedelta(days=delta)
        return d + timedelta(days=7) if d < loc - timedelta(hours=1) else d
    if part == "明晚" or re.search(r"明日|明天", sent):
        return base + timedelta(days=1)
    if part == "凌晨" and re.search(r"今晚|今夜|明日|明天|次日", sent) and base < loc:
        return base + timedelta(days=1)
    if base < loc - timedelta(hours=1):                     # 只写了钟点：取最近的下一次
        base += timedelta(days=1)
    return base


def _resolve_en(m, ref: datetime) -> datetime | None:
    hh, mm, ap, tz = m.groups()
    h, mi = int(hh), int(mm)
    if ap and ap.lower().startswith("p") and h < 12:
        h += 12
    if ap and ap.lower().startswith("a") and h == 12:
        h = 0
    z = timezone.utc if tz.upper() in ("UTC", "GMT") else ET_TZ
    loc = ref.astimezone(z)
    d = loc.replace(hour=h, minute=mi, second=0, microsecond=0)
    return d + timedelta(days=1) if d < loc - timedelta(hours=1) else d


def macro_events_for_item(item: dict) -> list[dict]:
    """一条快讯 → 宏观发布事件（预告带发布时间；确认 = 已公布，按发布时间记）。只认美国数据与美联储。"""
    text = item.get("content") or item.get("title") or ""
    received = _parse(item.get("received_at")) or datetime.now(timezone.utc)
    published = _parse(item.get("create_time_utc")) or received
    body = nr.body_text(text)
    if not body or re.search(r"(?i)辟谣|谣言|演练|测试", body):
        return []
    out: dict[tuple, dict] = {}
    for sent in re.split(r"[。；;！!？?\n]+", body):
        if not sent.strip() or not re.search(MACRO_US + "|CPI|PPI|非农|FOMC|PCE|GDP", sent):
            continue
        if re.match(r"\s*(此前|据此前|去年|上月|上周)", sent):
            continue
        kinds = [k for k, p in MACRO_KINDS.items() if re.search(p, sent)]
        if not kinds:
            continue
        when, how = None, None
        if re.search(SCHEDULE, sent):
            m = re.search(_T_EN, sent)
            when = _resolve_en(m, published) if m else None
            if when is None:
                m = re.search(_T_CN, sent)
                when = _resolve_cn(m, sent, published) if m else None
            how = "scheduled" if when else None
        if when is None and re.search(RELEASED, sent) and not re.search(NOT_RELEASED, sent):
            when, how = published, "released"
        if when is None:
            continue
        when = when.astimezone(timezone.utc)
        if not (published - timedelta(hours=2) <= when <= published + timedelta(days=8)):
            continue
        for k in kinds:
            key = (k, round(when.timestamp() / 900))
            if key in out:
                continue
            out[key] = {"id": event_id(f"*:{k}", "macro", when), "target": f"*:{k}", "category": "macro", "bias": "neutral",
                        "attribution": how, "scheduled_utc": _iso(when), "received_utc": _iso(received),
                        "published_utc": _iso(published), "latency_s": round((received - published).total_seconds(), 1),
                        "until_utc": _iso(when + timedelta(hours=6)), "source": item.get("source", ""),
                        "sources": [item.get("source", "")], "channel": item.get("category") or "",
                        "title": (item.get("title") or text)[:200], "url": item.get("link") or ""}
    return list(out.values())
