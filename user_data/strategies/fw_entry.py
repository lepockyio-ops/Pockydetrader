"""入场下单方式（v2.19；v2.20 默认 auto）：taker（直接成交）/ maker（挂同侧最优价）/ limit（挂策略给的价格）。只依赖标准库。

配置（freqtrade 配置文件，用户设定）：
  "fw_entry": {
    "mode": "auto",                  # auto（默认，v2.20：三种都开放，策略逐个信号选）/ taker / maker / limit（锁定只用一种）
    "max_wait_min": 60,              # 挂单（maker / limit）最长等待（分钟，示例值）
    "taker_wait_min": 3,             # 直接成交单最长等待（分钟，示例值；v2.20 起由框架撤单，freqtrade 的 unfilledtimeout 是硬上限）
    "cancel_on_opposite_signal": true,   # 最新 K 线出现反向入场信号时撤单
    "limit_fallback": "skip"         # limit 模式下信号行没写 fw_entry_price：skip（不下单）/ taker（按对手价）
  }
  freqtrade 的 "unfilledtimeout.entry" 是硬上限，必须 ≥ 会用到的最长等待（auto / maker / limit：max_wait_min；taker：taker_wait_min），
  否则 freqtrade 会先撤单：bot_start 检查。

auto 模式下每个信号的下单方式（策略在信号行写，框架写进 enter_tag 的 m=）：
  fw_entry_mode = taker / maker / limit；没写时：有 fw_entry_price → limit，否则 → taker（与 v2.18 及以前相同）。
  写了无效值：拒绝入场。锁定模式（mode 不是 auto）时忽略 fw_entry_mode。
  只挂 maker 单（post-only）用 freqtrade 自己的 "order_time_in_force": {"entry": "PO"}；freqtrade 2026.11 在本框架接入的交易所里
  只有 Binance 支持 PO（OKX、Hyperliquid 只有 GTC / IOC），taker 模式不能配 PO（会被交易所拒单）。

挂单价格（做多为例，做空方向相反）：
  - maker：买一价（订单簿取不到时，例如回测，用 freqtrade 给的价格）；
  - limit：策略在信号行写的 fw_entry_price；高于当前卖一价时按卖一价（那就是直接成交）；
  - 三种模式都不超过 fw_entry_cap（做多是上限，做空是下限）。
  计划止损按挂单价过护栏，仓位、杠杆也按挂单价算（freqtrade 先算价格再算仓位）。

挂单期间（每轮循环，回测里每根 K 线）撤单的条件，按顺序：
  1. 已部分成交 → 撤剩余（已成交部分马上挂止损，v2.7 起的规则）；
  2. 挂单超过 max_wait_min；
  3. 价格先穿过计划止损（做多：最新收盘价 ≤ 止损）——这时成交就等于立刻止损；
  4. 最新 K 线出现反向入场信号（cancel_on_opposite_signal）；
  5. 入场检查会拒绝的情况出现：事件窗口、资产类别（休市、收盘缓冲、个股事件）、新闻守卫。
"""
from __future__ import annotations

SIGNAL_MODES = ("taker", "maker", "limit")
MODES = ("auto",) + SIGNAL_MODES
DEFAULTS = {"mode": "auto", "max_wait_min": 60, "taker_wait_min": 3, "cancel_on_opposite_signal": True, "limit_fallback": "skip"}
PO_EXCHANGES = ("binance",)       # freqtrade 2026.11 的 order_time_in_force 含 "PO"（Bybit、Bitget 也支持，v2.41 起不再接入）


def parse(config: dict) -> dict:
    """配置 → 完整设置；取值无效 ValueError。"""
    raw = (config or {}).get("fw_entry") or {}
    if not isinstance(raw, dict):
        raise ValueError("fw_entry 必须是对象")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"fw_entry 含未知字段：{sorted(unknown)}")
    c = {**DEFAULTS, **raw}
    if c["mode"] not in MODES:
        raise ValueError(f"fw_entry.mode 必须是 {MODES} 之一，收到 {c['mode']!r}")
    if c["limit_fallback"] not in ("skip", "taker"):
        raise ValueError("fw_entry.limit_fallback 必须是 skip 或 taker")
    for k in ("max_wait_min", "taker_wait_min"):
        if float(c[k]) <= 0:
            raise ValueError(f"fw_entry.{k} 必须为正")
    return c


def effective_mode(cfg: dict, plan: dict | None) -> str:
    """这个信号实际用的下单方式。锁定模式直接用配置；auto：信号的 fw_entry_mode，没写时有挂单价 → limit，否则 → taker。
    信号写了无效值时原样返回（调用方拒绝入场）。"""
    if cfg["mode"] != "auto":
        return cfg["mode"]
    m = str((plan or {}).get("mode") or "").strip().lower()
    if m:
        return m
    return "limit" if (plan or {}).get("entry") else "taker"


def unfilled_entry_minutes(config: dict) -> float | None:
    """freqtrade unfilledtimeout.entry 换算成分钟（没写返回 None）。"""
    u = (config or {}).get("unfilledtimeout") or {}
    if "entry" not in u:
        return None
    v = float(u["entry"])
    return v / 60 if u.get("unit", "minutes") == "seconds" else v


def config_problems(config: dict) -> list[str]:
    """与 freqtrade 设置的一致性：等待时间、post-only。"""
    try:
        c = parse(config)
    except ValueError as e:
        return [str(e)]
    probs = []
    ut = unfilled_entry_minutes(config)
    need = float(c["taker_wait_min"]) if c["mode"] == "taker" else max(float(c["max_wait_min"]), float(c["taker_wait_min"]))
    if ut is not None and ut < need:
        probs.append(f"unfilledtimeout.entry = {ut:g} 分钟 < 需要的等待 {need:g} 分钟（{c['mode']} 模式）："
                     "freqtrade 会先撤单，把 unfilledtimeout.entry 调到不小于它")
    tif = str(((config or {}).get("order_time_in_force") or {}).get("entry", "GTC")).upper()
    name = str(((config or {}).get("exchange") or {}).get("name", "")).lower()
    if tif == "PO" and c["mode"] in ("taker", "auto"):
        probs.append(f"{c['mode']} 模式不能配 order_time_in_force.entry = PO（直接成交的单会被交易所拒绝；PO 只配锁定的 maker / limit 模式）")
    if tif == "PO" and name and name not in PO_EXCHANGES:
        probs.append(f"{name} 在 freqtrade 2026.11 里不支持 PO（支持的：{', '.join(PO_EXCHANGES)}）")
    return probs


def order_price(mode: str, side: str, proposed: float, best_same: float | None, limit_price: float | None,
                cap: float | None, fallback: str = "skip") -> float | None:
    """挂单价格；None = 不下单。proposed：freqtrade 按 entry_pricing 给的价格（模板配置是对手价）；best_same：同侧最优价。"""
    short = side == "short"
    if mode == "maker":
        px = best_same if best_same and best_same > 0 else proposed
    elif mode == "limit":
        if not limit_price or limit_price != limit_price or limit_price <= 0:
            if fallback != "taker":
                return None
            px = proposed
        else:
            px = max(limit_price, proposed) if short else min(limit_price, proposed)   # 比对手价更差 = 直接成交，按对手价
    else:
        px = proposed
    if cap:
        px = max(px, cap) if short else min(px, cap)
    return px if px and px > 0 else None


def research_penetration(px: float, side: str, pct: float) -> float:
    """研究压力方案 fillthru：回测里把挂单价往“更难成交”的方向挪 pct%（做多更低、做空更高），近似“价格要穿过挂单价才成交”。
    代价：成交价也随之更优 pct%，结果仍略偏乐观（见 docs/REFERENCE.md）。"""
    k = float(pct or 0) / 100
    return px * (1 + k) if side == "short" else px * (1 - k)


def cancel_reason(cfg: dict, side: str, age_min: float, filled: float, last_close: float | None, stop: float | None,
                  opposite_signal: bool, gate_reason: str | None, mode: str | None = None) -> str | None:
    """挂着的入场单要不要撤（返回原因或 None）。mode：这笔订单实际的下单方式（默认按配置）。
    直接成交单（taker）只看部分成交与 taker_wait_min。"""
    mode = mode or cfg["mode"]
    if filled > 0:
        return "partial_fill"
    if mode == "taker":
        return "taker_wait" if age_min >= float(cfg["taker_wait_min"]) else None
    if age_min >= float(cfg["max_wait_min"]):
        return "max_wait"
    if stop and last_close and last_close == last_close:
        if (side == "short" and last_close >= stop) or (side != "short" and last_close <= stop):
            return "stop_crossed_before_fill"
    if cfg["cancel_on_opposite_signal"] and opposite_signal:
        return "opposite_signal"
    if gate_reason:
        return f"gate:{gate_reason}"
    return None
