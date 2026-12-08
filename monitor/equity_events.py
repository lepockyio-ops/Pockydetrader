"""美股财报日历（v2.30）：从 Nasdaq 公开财报日历抓取个股财报日期，写成资产类别 us_equity 读取的个股事件文件
（fw_asset_classes.us_equity.events_file，格式见 user_data/strategies/fw_assets.load_equity_events）。只依赖标准库，不需要 API Key。

来源：https://api.nasdaq.com/api/calendar/earnings?date=YYYY-MM-DD（Nasdaq 网站财报日历页面用的公开接口）
2026-12-08 实测（已核验事实）：
- 不需要 Key；要带浏览器风格的 User-Agent；
- 每天一份列表，字段 symbol / name / time（time-pre-market、time-after-hours、time-not-supplied）/ marketCap 等；
- 过去日期也能查（2025-01-30、2026-10-28 可查），但历史日期的 time 全是 time-not-supplied；周末返回空列表。
未知：接口没有公开文档、限频和使用条款；可能随时改版 → 默认每天一次请求、间隔 1 秒，失败时保留上一版数据。

财报时间（用户设定，2026-12-08 确认）：
- 盘前（time-pre-market）→ 当天 08:00 美东；盘后（time-after-hours）→ 当天 16:00 美东；
- 时间未知（time-not-supplied）→ 盘前、盘后两个时间都写一条（偏保守，窗口更宽）。
回测注意：历史文件用的是最终的财报日期；公司当时是否已经公布这个日期未知（可能有轻微前视），见 docs/REFERENCE.md。

用法：
  python monitor/equity_events.py --out user_data/equity_events.json                       # 今天起 21 天（实盘每天跑）
  python monitor/equity_events.py --out user_data/equity_events.json --since 2026-08-01    # 回填历史（回测用）
  python monitor/equity_events.py --out live.json --snapshot-dir snaps/                    # 另存当天快照（v2.31）
  python monitor/equity_events.py --build-pit snaps/ --out pit.json                         # 快照 → 按当时可见的历史（回测用）
退出码：0 = 正常（个别远期日期失败只记录）；1 = 严重失败：未来 3 个交易日内有日期抓取失败、失败超过 5 天（示例值）
或检查未通过——这时不刷新 generated_at（过期检查照常生效），失败日期保留上一版数据；2 = 无法写文件

v2.31：
- 每个事件带 first_seen（第一次出现在日历里的时间，跨次运行保留）；
- --snapshot-dir：每天另存一份压缩快照；--build-pit 把全部快照合成历史文件，事件带 first_seen 和 dropped_after
  （之后的快照里在抓取范围内却不见了，例如改期），框架回测只在当时可见的时段使用它，没有前视。
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
URL = "https://api.nasdaq.com/api/calendar/earnings?date={d}"
UA = "Mozilla/5.0 (X11; Linux x86_64) s03-equity-events/1.0"

# 财报时间（用户设定）：Nasdaq 的 time 字段 → 美东时刻列表
TIMING = {
    "time-pre-market": ("pre", [(8, 0)]),
    "time-after-hours": ("after", [(16, 0)]),
}
UNKNOWN = ("unknown", [(8, 0), (16, 0)])


def fetch_day(d: date, timeout: float = 20.0, tries: int = 3) -> list[dict]:
    """某一天的财报列表（Nasdaq 原始行）。网络或格式错误抛 RuntimeError。"""
    req = urllib.request.Request(URL.format(d=d.isoformat()), headers={"User-Agent": UA, "Accept": "application/json"})
    err = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                js = json.loads(r.read().decode("utf-8", "replace"))
            data = js.get("data") or {}
            rows = data.get("rows")
            if rows is None and data.get("asOf") is None:
                raise ValueError("缺少 data.rows")
            return list(rows or [])
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, AttributeError) as e:
            err = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"{d}：{type(err).__name__}: {err}")


def rows_to_events(d: date, rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        sym = str(r.get("symbol") or "").strip().upper()
        if not sym:
            continue
        timing, hm = TIMING.get(str(r.get("time") or ""), UNKNOWN)
        for h, m in hm:
            t = datetime(d.year, d.month, d.day, h, m, tzinfo=ET).astimezone(UTC)
            out.append({"symbol": sym, "time_utc": t.isoformat().replace("+00:00", "Z"), "type": "earnings",
                        "timing": timing, "date_et": d.isoformat(), "name": str(r.get("name") or "")[:80],
                        "source": "nasdaq"})
    return out


def _key(e: dict) -> tuple:
    return (str(e.get("symbol")), str(e.get("time_utc")))


def merge(previous: dict | None, fetched: dict[str, list[dict]], now: datetime, keep_days: float | None) -> dict:
    """抓到的日期整天替换；没抓到 / 失败的日期保留上一版。keep_days：只保留最近这么多天以前的事件（None = 全保留）。
    first_seen：上一版已有的事件沿用它的 first_seen，新事件记为 now（v2.31）。"""
    prev_ev = (previous or {}).get("events") or []
    seen = {_key(e): e.get("first_seen") for e in prev_ev if e.get("first_seen")}
    stamp = now.isoformat().replace("+00:00", "Z")
    old = [e for e in prev_ev if e.get("date_et") not in fetched]
    new = [{**e, "first_seen": seen.get(_key(e), stamp)} for day in fetched.values() for e in day]
    evs = old + new
    if keep_days is not None:
        cut = (now - timedelta(days=keep_days)).date().isoformat()
        evs = [e for e in evs if str(e.get("date_et", "9999")) >= cut]
    evs.sort(key=lambda e: (e["time_utc"], e["symbol"]))
    return {"generated_at": stamp, "source": "nasdaq earnings calendar",
            "timing_rule": {"pre": "08:00 ET", "after": "16:00 ET", "unknown": "08:00 ET + 16:00 ET"},
            "events": evs}


def sanity(fetched: dict[str, list[dict]]) -> list[str]:
    """工作日连续 3 天以上没有任何财报：接口可能改版或被拦（模型推断：正常财报季外每个工作日也有几十家）。"""
    probs, empty = [], 0
    for k in sorted(fetched):
        if date.fromisoformat(k).weekday() >= 5:
            continue
        empty = empty + 1 if not fetched[k] else 0
        if empty >= 3:
            probs.append(f"连续 3 个以上工作日没有财报（到 {k}）：接口可能改版")
            break
    return probs


def critical(failed_days: list[date], today: date, max_failed: int = 5, near_trading_days: int = 3) -> bool:
    """v2.31：严重失败 = 未来 near_trading_days 个工作日（含今天）内有日期失败，或失败天数超过 max_failed（示例值）。"""
    near, d = set(), today
    while len(near) < near_trading_days:
        if d.weekday() < 5:
            near.add(d)
        d += timedelta(days=1)
    return len(failed_days) > max_failed or any(x in near for x in failed_days)


def snapshot(data: dict, snap_dir: str, today: date) -> str:
    """当天快照：<dir>/equity_events_YYYYMMDD.json.gz（同一天重复运行覆盖）。"""
    os.makedirs(snap_dir, exist_ok=True)
    path = os.path.join(snap_dir, f"equity_events_{today:%Y%m%d}.json.gz")
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def build_pit(snap_dir: str) -> dict:
    """全部快照 → 按当时可见的历史：每个事件 first_seen = 最早出现的时间；之后某份快照的抓取范围覆盖了它的日期
    （且那天没有抓取失败），却没有它 → dropped_after = 那份快照的时间（改期或撤销）。"""
    snaps = []
    for f in sorted(glob.glob(os.path.join(snap_dir, "equity_events_*.json.gz"))):
        try:
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                snaps.append(json.load(fh))
        except (OSError, ValueError):
            continue
    snaps.sort(key=lambda d: str(d.get("generated_at")))
    first, last_idx, info = {}, {}, {}
    for i, d in enumerate(snaps):
        for e in d.get("events") or []:
            k = _key(e)
            fs = e.get("first_seen") or d.get("generated_at")
            first[k] = min(first.get(k, fs), fs)
            last_idx[k] = i
            info[k] = e
    out = []
    for k, e in info.items():
        ev = {**e, "first_seen": first[k]}
        for d in snaps[last_idx[k] + 1:]:
            lo, hi = d.get("fetched_from"), d.get("fetched_until")
            if lo and hi and lo <= e["date_et"] <= hi and e["date_et"] not in (d.get("failed_dates") or []) \
                    and str(d.get("generated_at")) < e["time_utc"]:
                ev["dropped_after"] = d["generated_at"]
                break
        out.append(ev)
    out.sort(key=lambda e: (e["time_utc"], e["symbol"]))
    gen = snaps[-1]["generated_at"] if snaps else datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return {"generated_at": gen, "source": "nasdaq earnings calendar (snapshots)", "pit": True,
            "snapshots": len(snaps), "events": out}


def write_atomic(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=0)
    os.replace(tmp, path)


def main(argv=None, fetch=fetch_day) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--days", type=int, default=21, help="向后抓多少天（默认 21）")
    ap.add_argument("--since", default="", help="从这个日期（UTC 日期）抓起，用于回填历史")
    ap.add_argument("--keep-days", type=float, default=None, help="只保留最近 N 天以前的事件（默认全保留）")
    ap.add_argument("--sleep", type=float, default=1.0, help="每次请求间隔秒数（对方限频未知）")
    ap.add_argument("--snapshot-dir", default="", help="v2.31：另存当天快照的目录")
    ap.add_argument("--build-pit", default="", help="v2.31：把这个目录里的快照合成按当时可见的历史，写到 --out")
    a = ap.parse_args(argv)
    if a.build_pit:
        data = build_pit(a.build_pit)
        try:
            write_atomic(a.out, data)
        except OSError as e:
            print(json.dumps({"ok": False, "error": f"无法写文件：{e}"}, ensure_ascii=False))
            return 2
        print(json.dumps({"ok": data["snapshots"] > 0, "out": a.out, "snapshots": data["snapshots"],
                          "events": len(data["events"])}, ensure_ascii=False))
        return 0 if data["snapshots"] else 1
    now = datetime.now(UTC)
    today = now.astimezone(ET).date()
    start = date.fromisoformat(a.since) if a.since else today
    days = [start + timedelta(days=i) for i in range((today - start).days + a.days + 1)]
    previous = None
    try:
        with open(a.out, encoding="utf-8") as f:
            previous = json.load(f)
    except (OSError, ValueError):                           # 第一次运行没有文件，或文件损坏：从头写
        previous = None
    fetched, failed, failed_days = {}, [], []
    for i, d in enumerate(days):
        try:
            fetched[d.isoformat()] = rows_to_events(d, fetch(d))
        except RuntimeError as e:
            failed.append(str(e))
            failed_days.append(d)
        if a.sleep and i < len(days) - 1:
            time.sleep(a.sleep)
    probs = sanity(fetched)
    bad = bool(probs) or critical(failed_days, today)
    data = merge(previous, fetched, now, a.keep_days)
    data.update(fetched_from=days[0].isoformat(), fetched_until=days[-1].isoformat(),
                failed_dates=[d.isoformat() for d in failed_days])
    if bad and previous and previous.get("generated_at"):     # v2.31（审查）：严重失败不刷新新鲜度，过期检查照常生效
        data["generated_at"] = previous["generated_at"]
        data["last_attempt_at"] = now.isoformat().replace("+00:00", "Z")
    try:
        write_atomic(a.out, data)
        snap = snapshot(data, a.snapshot_dir, today) if a.snapshot_dir and not bad else None
    except OSError as e:
        print(json.dumps({"ok": False, "error": f"无法写文件：{e}"}, ensure_ascii=False))
        return 2
    n_sym = len({e["symbol"] for e in data["events"]})
    print(json.dumps({"ok": not bad, "out": a.out, "days_fetched": len(fetched), "failed": failed[:10],
                      "critical": bad, "problems": probs, "events": len(data["events"]), "symbols": n_sym,
                      "snapshot": snap}, ensure_ascii=False))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
