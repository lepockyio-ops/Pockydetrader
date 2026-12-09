"""新闻事件：给策略的数据列 + 按方向的守卫 + 影子账本（v2.22）。只依赖标准库与 pandas，框架调用。

事件来源（都可选，都是“只读文件”）：
  - news_events.json：EQN 事件触发进程实时写（S03_NEWS_EVENTS_FILE，fwresearch/eqn.py）；
  - news_blocks.json：BlockBeats / Odaily 每 5 分钟写（S03_NEWS_FILE，v2.4 起的守卫文件），按类别换算成同样的事件；
  - 回测：事件历史文件（S03_NEWS_EVENTS_HISTORY，`python -m fwresearch news history` 生成）。
同一（目标, 类别）30 分钟内的多条合并为一个事件，收到时间取最早的。
v2.33：交易所级事件（"@交易所"）按“件”合并：与上一条相隔不到 12 小时的后续报道都并入同一事件、不延长守卫，守卫从第一条报道起最多 12 小时（VENUE_CLUSTER_H，用户设定）。

配置（freqtrade 配置文件，用户设定；以下是默认值，均为示例值）：
  "fw_news": {
    "live_orders": false,        # 实盘（dry_run = false 且不是官方模拟盘）是否真实下新闻单；false = 只写影子账本
    "signal_max_age_s": 300,     # 收到后多少秒内算“新”事件，可作为信号
    "max_publish_age_s": 900,    # 新闻自带发布时间早于这么多秒的，不算新事件（旧闻重发、启动时拉到的旧快讯）
    "backtest_latency_s": 60,    # 回测里假设的“收到 → 能下单”延迟（回填数据的收到时间就是发布时间，偏乐观）
    "shadow_file": "news_shadow.jsonl",   # 相对 user_data_dir
    "reanalyze": true            # 出现新事件时让相关交易对立即重新评估信号（不等下一根 K 线）
  }

给策略的列（只在策略声明 uses_news = True 时生成；没有事件的行为空 / 0）：
  news_bias          -1 利空 / +1 利好 / 0
  news_category      security / delisting / enforcement / withdrawal_halt / depeg / outage / unlock / listing
  news_event_id      事件编号；策略要按事件下单时，把它写进 fw_news_ev 列（框架写进入场计划，用于去重和影子账本）
  news_attribution   rule（规则：币种是主语）/ tag（EQN 币种标签，可能误归属）
  news_age_s         信号时刻距收到事件的秒数
  news_venue_risk    1 = 本交易所的交易所级事件生效中（v2.32 起框架对任何交易所级事件只拦新开多单）
实盘：只在最后一根已收盘 K 线上出现（事件“新”的那段时间）；回测：放在“收到时间 + backtest_latency_s”之后
第一个可以下单的 K 线的信号行上（freqtrade 回测在下一根 K 线开盘成交）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

BIAS = {"security": "bearish", "delisting": "bearish", "enforcement": "bearish", "withdrawal_halt": "bearish",
        "depeg": "bearish", "outage": "bearish", "unlock": "bearish", "listing": "bullish", "macro": "neutral"}
DEFAULTS = {"live_orders": False, "signal_max_age_s": 300, "max_publish_age_s": 900, "backtest_latency_s": 60,
            "shadow_file": "news_shadow.jsonl", "reanalyze": True,
            # v2.25：宏观数据发布守卫（并入新闻）：快讯确认了发布时间（预告）或已经公布（确认）后，在发布前 / 后这么多分钟内
            # 拒绝一切新开仓。可关闭；没有相关快讯时不拦（不是必要条件）。时长是示例值。
            "macro_guard": True, "macro_before_min": 120, "macro_after_min": 60}
MERGE_MIN = 30
# v2.33（用户设定，2026-12-09）：交易所级事件（"@交易所"）按“件”算，不按报道算。同一交易所、同一类别：
#   第一条报道起 VENUE_CLUSTER_H 小时内的后续报道并入同一事件，不延长守卫；守卫从第一条报道起最多 VENUE_CLUSTER_H 小时。
#   VENUE_CLUSTER_CHAIN = True：与上一条报道相隔不到 VENUE_CLUSTER_H 小时就算同一件事（连续报道只拦一次）。
#   回测（事件历史文件）与实盘都经过 merge()，旧的历史文件不用重新生成也按新口径合并。
#   与 fwresearch/blockbeats.py 的同名常量必须一致（测试检查）。
VENUE_CLUSTER_H = 12
VENUE_CLUSTER_CHAIN = True                      # 用户选择（2026-12-09）：连续报道都算同一件事
COLUMNS = ("news_bias", "news_category", "news_event_id", "news_attribution", "news_age_s", "news_venue_risk", "news_macro")


def settings(config: dict) -> dict:
    raw = (config or {}).get("fw_news") or {}
    if not isinstance(raw, dict):
        raise ValueError("fw_news 必须是对象")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"fw_news 含未知字段：{sorted(unknown)}")
    c = {**DEFAULTS, **raw}
    for k in ("signal_max_age_s", "max_publish_age_s"):
        if float(c[k]) <= 0:
            raise ValueError(f"fw_news.{k} 必须为正")
    if float(c["backtest_latency_s"]) < 0:
        raise ValueError("fw_news.backtest_latency_s 不能为负")
    if not all(isinstance(c[k], bool) for k in ("live_orders", "reanalyze", "macro_guard")):
        raise ValueError("fw_news.live_orders / reanalyze / macro_guard 必须是 true 或 false")
    for k in ("macro_before_min", "macro_after_min"):
        if isinstance(c[k], bool) or not isinstance(c[k], (int, float)) or float(c[k]) < 0:
            raise ValueError(f"fw_news.{k} 必须是不小于 0 的分钟数")
    return c


def _t(s) -> datetime | None:
    if not s:
        return None
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def coin_of(pair: str) -> str:
    """交易对 → 新闻里的币种代码：1000PEPE/USDT:USDT → PEPE，kPEPE（Hyperliquid）→ PEPE。"""
    base = str(pair).split("/")[0]
    m = re.match(r"^(?:1000000|1000|100|1M|k)(?=[A-Z])", base)
    return (base[m.end():] if m else base).upper()


def from_blocks(data: dict | None) -> list[dict]:
    """news_blocks.json（BlockBeats / Odaily）→ 事件。"""
    out = []
    for b in (data or {}).get("blocks") or []:
        cat = b.get("category")
        if cat not in BIAS or not b.get("target"):
            continue
        rec = b.get("received_at") or b.get("until_utc")
        out.append({"id": hashlib.sha1(f"{b['target']}|{cat}|{b.get('news_id')}|{b.get('source')}".encode()).hexdigest()[:10],
                    "target": b["target"], "category": cat, "bias": BIAS[cat], "attribution": "rule",
                    "received_utc": rec, "published_utc": None, "until_utc": b.get("until_utc"),
                    "source": b.get("source", ""), "title": b.get("title", ""), "url": b.get("link", ""),
                    **({"scheduled_utc": b["scheduled_utc"]} if b.get("scheduled_utc") else {})})
    return out


def _same_venue(x: dict, r: datetime) -> bool:
    head = _t(x["received_utc"])
    anchor = (_t(x.get("last_report_utc")) or head) if VENUE_CLUSTER_CHAIN else head
    return timedelta(0) <= r - anchor < timedelta(hours=VENUE_CLUSTER_H) or abs(head - r) <= timedelta(minutes=MERGE_MIN)


def merge(events: list[dict]) -> list[dict]:
    """同一（目标, 类别）MERGE_MIN 分钟内只留最早收到的一条（截止取最晚）。
    v2.33：交易所级事件按“件”合并（见 VENUE_CLUSTER_H），后续报道不延长截止，截止封顶。"""
    out: list[dict] = []
    for e in sorted(events, key=lambda x: str(x.get("received_utc") or "")):
        r = _t(e.get("received_utc"))
        if r is None or e.get("category") not in BIAS:
            continue
        if str(e.get("target") or "").startswith("@") and not e.get("scheduled_utc"):
            same = next((x for x in reversed(out) if x["target"] == e["target"] and x["category"] == e["category"]), None)
            if same and _same_venue(same, r):
                same["reports"] = int(same.get("reports") or 1) + int(e.get("reports") or 1)
                same["last_report_utc"] = e.get("last_report_utc") or e["received_utc"]
                if e.get("attribution") == "rule":
                    same["attribution"] = "rule"
                continue
            start = _t(e.get("published_utc")) or r
            u = _t(e.get("until_utc"))
            cap = start + timedelta(hours=VENUE_CLUSTER_H)
            out.append({**e, "bias": e.get("bias") or BIAS[e["category"]],
                        "until_utc": (min(u, cap) if u else cap).isoformat(), "reports": int(e.get("reports") or 1)})
            continue
        same = next((x for x in out if x["target"] == e["target"] and x["category"] == e["category"]
                     and ((abs(_t(x["scheduled_utc"]) - _t(e["scheduled_utc"])) <= timedelta(minutes=15)
                           or (e.get("attribution") == "released"
                               and timedelta(0) <= _t(e["scheduled_utc"]) - _t(x["scheduled_utc"]) <= timedelta(hours=6)))
                          if x.get("scheduled_utc") and e.get("scheduled_utc")
                          else abs(_t(x["received_utc"]) - r) <= timedelta(minutes=MERGE_MIN))), None)
        if same:
            if str(e.get("until_utc") or "") > str(same.get("until_utc") or ""):
                same["until_utc"] = e["until_utc"]
            if e.get("attribution") == "rule":
                same["attribution"] = "rule"
            continue
        out.append({**e, "bias": e.get("bias") or BIAS[e["category"]]})
    return out


def read_json(path: str | None) -> tuple[dict | None, float | None]:
    if not path or not os.path.exists(path):
        return None, None
    mt = os.path.getmtime(path)
    try:
        return json.loads(Path(path).read_text("utf-8")), mt
    except (OSError, ValueError):
        return {}, mt


def file_state(data: dict | None, now: datetime, max_age_min: float) -> str:
    """disabled / ok / degraded / stale / error（与 fwresearch.blockbeats.load_blocks 同一口径）。"""
    if data is None:
        return "disabled"
    gen = _t((data or {}).get("generated_at"))
    if gen is None:
        return "error"
    if now - gen > timedelta(minutes=max_age_min):
        return "stale"
    if any(not (v or {}).get("ok") for v in ((data or {}).get("sources") or {}).values()):
        return "degraded"
    return "ok"


def active(events: list[dict], now: datetime) -> list[dict]:
    return [e for e in events if (_t(e.get("received_utc")) or now) <= now < (_t(e.get("until_utc")) or now)]


def macro_window(e: dict, cfg: dict) -> tuple[datetime, datetime] | None:
    s = _t(e.get("scheduled_utc"))
    if e.get("category") != "macro" or s is None:
        return None
    return s - timedelta(minutes=float(cfg["macro_before_min"])), s + timedelta(minutes=float(cfg["macro_after_min"]))


def in_macro_window(events: list[dict], now: datetime, cfg: dict) -> dict | None:
    """当前是否在某个宏观发布窗口里（只用已经收到的快讯：收到之前不知道有这个事件）。"""
    if not cfg.get("macro_guard"):
        return None
    for e in events:
        w = macro_window(e, cfg)
        r = _t(e.get("received_utc"))
        if w and r and r <= now and w[0] <= now <= w[1]:
            return e
    return None


def guard(events: list[dict], coin: str, venue: str, is_short: bool, now: datetime, cfg: dict | None = None) -> str | None:
    """按方向的守卫（v2.22）：利空只拦做多；利好只拦做空。
    v2.25：宏观发布窗口（快讯确认的 CPI、非农、议息等）拦全部方向。
    v2.32（用户设定）：交易所级事件（被盗、宕机、暂停提现等，target 为 "@交易所"）不论是哪个交易所、包括本交易所，
    都当作全市场利空：拦所有币种的新开多单，放行做空。venue 参数保留（兼容调用方），守卫不再用它。返回原因或 None。"""
    m = in_macro_window(events, now, cfg or DEFAULTS)
    if m:
        return f"macro:{m['target'][2:]}@{m['scheduled_utc'][:16]}"
    for e in active(events, now):
        if e.get("category") == "macro":
            continue
        tgt = e["target"]
        if tgt.startswith("@"):
            if not is_short:
                return f"{e['category']}:{tgt}"
            continue
        if tgt == coin.upper():
            if (e["bias"] == "bearish" and not is_short) or (e["bias"] == "bullish" and is_short):
                return f"{e['category']}:{tgt}"
    return None


def is_fresh(e: dict, now: datetime, cfg: dict) -> bool:
    r, p = _t(e.get("received_utc")), _t(e.get("published_utc"))
    if r is None or r > now or (now - r).total_seconds() > float(cfg["signal_max_age_s"]):
        return False
    return p is None or (now - p).total_seconds() <= float(cfg["max_publish_age_s"])


def _empty(index) -> pd.DataFrame:
    return pd.DataFrame({"news_bias": 0, "news_category": None, "news_event_id": None, "news_attribution": None,
                         "news_age_s": float("nan"), "news_venue_risk": 0, "news_macro": 0}, index=index)


def _row(e: dict, age: float) -> dict:
    return {"news_bias": -1 if e["bias"] == "bearish" else 1, "news_category": e["category"], "news_event_id": e["id"],
            "news_attribution": e.get("attribution") or "rule", "news_age_s": round(age, 1)}


def live_columns(dates: pd.Series, coin: str, venue: str, events: list[dict], now: datetime, cfg: dict) -> pd.DataFrame:
    """实盘 / dry-run：只有最后一行（最近一根已收盘 K 线）可能带事件：取这个币最新的、仍然“新”的事件。"""
    out = _empty(dates.index)
    if dates.empty:
        return out
    last = dates.index[-1]
    fresh = [e for e in events if e["target"] == coin.upper() and is_fresh(e, now, cfg)]
    if fresh:
        e = max(fresh, key=lambda x: x["received_utc"])
        for k, v in _row(e, (now - _t(e["received_utc"])).total_seconds()).items():
            out.at[last, k] = v
    if any(e["target"] == f"@{venue.lower()}" for e in active(events, now)):
        out.at[last, "news_venue_risk"] = 1
    if in_macro_window(events, now, cfg):
        out.at[last, "news_macro"] = 1
    return out


def backtest_columns(dates: pd.Series, tf_seconds: int, coin: str, venue: str, events: list[dict], cfg: dict) -> pd.DataFrame:
    """回测：事件放在第一个满足“信号行收盘时间 ≥ 收到时间 + backtest_latency_s”的行（下一根开盘成交）；
    max_publish_age_s 同样生效。交易所级事件在生效期间的每一行标 news_venue_risk。"""
    out = _empty(dates.index)
    if dates.empty:
        return out
    d = pd.to_datetime(dates, utc=True)
    close_t = d + pd.Timedelta(seconds=tf_seconds)
    lat = pd.Timedelta(seconds=float(cfg["backtest_latency_s"]))
    for e in events:                                   # v2.25：宏观发布窗口（收到时间 + 延迟之后才算知道）
        w = macro_window(e, cfg) if cfg.get("macro_guard") else None
        if w:
            known = pd.Timestamp(_t(e["received_utc"])) + lat
            m = (close_t >= max(pd.Timestamp(w[0]), known)) & (close_t <= pd.Timestamp(w[1]))
            out.loc[m[m].index, "news_macro"] = 1
    for e in sorted((x for x in events if x["target"] == coin.upper()), key=lambda x: x["received_utc"]):
        r = pd.Timestamp(_t(e["received_utc"]))
        pos = int(close_t.searchsorted(r + lat, side="left"))
        if pos >= len(d):
            continue
        idx = d.index[pos]
        ct = close_t.iloc[pos]
        age = (ct - r).total_seconds()
        p = _t(e.get("published_utc"))
        if age > float(cfg["signal_max_age_s"]) + tf_seconds or (p and (ct - pd.Timestamp(p)).total_seconds()
                                                                 > float(cfg["max_publish_age_s"]) + tf_seconds):
            continue                                   # 周期太长时事件已经不“新”：与实盘一致，不给信号
        if out.at[idx, "news_event_id"] is None or (out.at[idx, "news_attribution"] == "tag" and e.get("attribution") == "rule"):
            for k, v in _row(e, age).items():
                out.at[idx, k] = v
    for e in events:
        if e["target"] == f"@{venue.lower()}":
            m = (close_t >= pd.Timestamp(_t(e["received_utc"])) + lat) & (close_t < pd.Timestamp(_t(e["until_utc"])))
            out.loc[m[m].index, "news_venue_risk"] = 1
    return out


def shadow_record(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
