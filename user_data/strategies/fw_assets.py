"""资产类别接口（v2.14）：让同一个框架交易“不是 24/7 的标的”，例如交易所的美股永续合约（Binance USDⓈ-M TradFi 永续，
TSLA/USDT:USDT 这类）。只依赖标准库，框架与 doctor 共用。

配置（freqtrade 配置文件，用户设定；默认 us_equity 的 pairs 为空 = 不启用）：
  "fw_asset_classes": {
    "us_equity": {
      "pairs": ["TSLA/USDT:USDT"],            # 属于这一类的交易对（还要自己加进 pair_whitelist）
      "calendar": "nyse",                     # 交易日历：24x7 / nyse / 用 fw_sessions.register_calendar 注册的名字
      "calendar_params": {"session": "regular", "extra_closed_dates": [], "extra_early_closes": []},
      "entry_after_open_min": 15,             # 开盘后多少分钟内不新开仓（示例值）
      "entry_before_close_min": 15,           # 收盘前多少分钟内不新开仓（示例值）
      "flat_before_close_min": 0,             # >0：每天收盘前这么多分钟平掉持仓（0 = 不做）
      "flat_before_gap": false,               # true：下一个交易日在 2 天以上之后（周末、节假日）时，收盘前平仓
      "flat_before_gap_min": 30,              # flat_before_gap 的提前量（分钟，示例值）
      "events_file": "",                      # 个股事件（财报、拆股、分红等）JSON；格式见 load_equity_events；
                                              # 空 = 读环境变量 S03_EQUITY_EVENTS_FILE（v2.30，monitor/equity_events.py 生成）
      "events_required": true,                # 实盘 / dry-run：事件文件缺失、损坏、过期时拒绝新开仓
      "events_max_age_days": 3,
      "event_before_min": 1440, "event_after_min": 60,   # 事件前后不新开仓（示例值）
      "flat_before_event": true,              # 持仓遇到 event_before_min 以内的个股事件：提前平仓
      "params": {"risk_per_trade": 0.0025},   # 覆盖框架参数：只能更严格（见 STRICTER），放宽直接报错
      "closed_entry_risk_scale": 0.5,         # v2.30：标的休市（盘后、周末、节假日）时也允许新开仓，单笔风险 × 这个系数（用户设定）；
                                              # null = 休市不开新仓
      "closed_gap_floor_pct": 3.0,            # v2.31：休市开仓时，定仓用的距离至少按这个跳空幅度算（%，用户设定）
      "event_aliases": {"AMDL": "AMD"}        # v2.30：合约代码 → 用哪个股票代码的个股事件（杠杆 ETF、改名等；用户设定）
    }
  }

不在任何类别里的交易对按加密货币处理（24x7，不做时段与个股事件检查）。交易所标为 TradFi（股票、商品）的合约必须
在某个类别里声明，否则拒绝入场（fail-closed，见 is_tradfi_market）。
"""
from __future__ import annotations

import json
import os
import re
from fnmatch import fnmatchcase
from datetime import datetime, timedelta, timezone

from fw_sessions import make_calendar

UTC = timezone.utc

# 类别可以覆盖的框架参数，以及“更严格”的方向：le = 只能调小，ge = 只能调大
STRICTER = {
    "risk_per_trade": "le",
    "max_position_leverage": "le",
    "stop_max_pct": "le",
    "max_hold_days": "le",
    "stop_min_pct": "ge",
    "liq_to_stop_multiple": "ge",
    "round_trip_cost": "ge",
    "funding_est": "ge",
    "max_net_exposure_r": "le",        # v2.51：类别单独设了才对这一类计同方向净敞口（美股按 class_reference 的 β）
}

CLASS_DEFAULTS = {
    "pairs": [],
    "calendar": "24x7",
    "calendar_params": {},
    "entry_after_open_min": 0,
    "entry_before_close_min": 0,
    "flat_before_close_min": 0,
    "flat_before_gap": False,
    "flat_before_gap_min": 30,
    "events_file": "",
    "events_required": True,
    "events_max_age_days": 3,
    "event_before_min": 1440,
    "event_after_min": 60,
    "flat_before_event": True,
    "params": {},
    "closed_entry_risk_scale": None,   # v2.30：None = 休市不开新仓；0 < x ≤ 1 = 休市可以开仓，单笔风险 × x
    "closed_gap_floor_pct": None,      # v2.31：休市开仓定仓用的最小距离（%）；None = 只按止损距离
    "event_aliases": {},               # v2.30：{"合约代码": "股票代码"}，个股事件按后者匹配（两个都匹配）
    # v2.18：自动归类。auto_tradfi = true 时，交易所标为 TradFi（见 TRADFI_MARKERS）、又不在排除名单里的交易对自动归到这个类别
    # （全市场白名单会带进几百个股票合约，逐个写 pairs 不现实）。只能有一个类别打开它。
    "auto_tradfi": False,
    "exclude_defaults": True,          # 用 DEFAULT_TRADFI_EXCLUDE（商品、外汇、非美股、海外指数、未上市公司）
    "exclude": [],                     # 追加的排除代码（正则，整段匹配，不区分大小写；按 symbol_aliases 匹配，XYZ-TSLA 也比 TSLA）
}

# 不按 NYSE 日历交易、不该自动归到 us_equity 的 TradFi 代码（示例值 / 模型推断：按 2026-11-21 ~ 12-03 读到的 OKX、Hyperliquid xyz 合约
# 与 freqtrade 自带的 Binance 档位表整理；交易所不提供“上市地 / 交易时段”字段，新上的非美股合约要你自己加进 exclude）。
# 被排除的 TradFi 合约不属于任何类别：框架照旧拒绝入场（fail-closed），全市场配置也把它们写进了 pair_blacklist。
DEFAULT_TRADFI_EXCLUDE = (
    # 商品（贵金属、能源、工业金属、算力租赁价格）与代币化黄金
    "XAU", "XAUT", "PAXG", "XAG", "XPT", "XPD", "XCU", "BZ", "CL", "HO", "NG", "NATGAS", "BRENTOIL", "GOLD", "GOLDJM",
    "SILVER", "COPPER", "PLATINUM", "PALLADIUM", "H100", "B200",
    # 外汇与美元指数
    "JPY", "EUR", "GBP", "EURUSD", "GBPUSD", "USDJPY", "USDBRL", "DXY",
    # 非美国交易时段的指数
    "KR200", "JP225", "NIFTY", "HSI",
    # 港股 / A 股（含港元计价与港股杠杆产品）
    "TENCENT", "TENCENTHKD", "XIAOMI", "XIAOMIHKD", "MEITUAN", "KUAISHOU", "POPMART", "WUXIBIO", "ZHONGJI", "ZHIPU",
    "ZHIPUHKD", "MINIMAX", "MINIMAXHKD", "GIGADEV", "GIGADEVICE", "CXMT", "CAMBRICON", "SMIC", "BYD", "LENOVOHKD",
    "KBHKD", "SHEINHKD", "CSOPSAMSUNG2L", "CSOPSKHYNIX2L", "CSOPSK2LHKD", "CSOPSS2LHKD",
    # 韩股
    "SAMSUNG", "SAMSUNGEM", "SMSN", "SKHYNIX", "SKHX", "SKHY", "HYUNDAI", "KIA", "NAVER", "KAKAO", "KBFG", "HANMI",
    "LGELECTRONICS", "LGENERGY", "SSBIOLOGICS", "DOOSBOT", "DOOSENER", "ELICE",
    # 日股
    "KIOXIA", "SOFTBANK", "MURATA", "ADVANTEST", "FASTRETAILING", "JPMUFG", "JPSONY", "LASERTEC", "SUMIELEC",
    "TAIYOYUDEN", "TOKYOEL", "TOYOTA",
    # 台股
    "MEDIATEK", "HONHAI", "NANYA", "TWASX", "TWDELTA", "TWTSM", "TWUMC", "WALSIN", "WINBOND", "YAGEO",
    # 印度股
    "RELIANCE", "JIO", "BHARTIARTL", "HDFCBANK", "HINDUNILVR", "ICICIBANK", "ITC", "LT", "SBIN", "TCS",
    # 未上市公司（没有交易所交易时段）
    "ANTHROPIC", "ANT", "ANTD", "ANTO", "OPENAI", "SPCX", "MOONSHOT", "SHEIN", "UNITREE", "POLYMARKET",
    # 本次无法确认上市地的代码（保守排除，确认是美股后可以从这里删掉）
    "NCLD", "PURRDAT", "KSTR", "ZCSH", "ECHO", "JMKE",
)

# 交易所把股票 / 商品等标成 TradFi 时用的原始字段（ccxt market["info"]）与取值。写法是通配模式（fnmatch，不区分大小写），
# 以 "!" 开头表示“字段存在且不匹配”。可以用配置 fw_tradfi_markers 整个替换。
#   - OKX：instCategory 1 = 加密货币，3 = 股票，4 = 商品（已核验：2026-11-21 读 OKX 公开 instruments，1 有 304 个、3 有 233 个、4 有 9 个永续）；
#     不是 1 的一律按 TradFi；
#   - Hyperliquid：HIP-3（第三方部署的永续市场，例如 xyz 的 XYZ-TSLA/USDC:USDC）带 hip3 = true（已核验）；HIP-3 里也可能有加密货币，
#     一律要求声明（它们的预言机、保证金和休市规则由部署方决定）；
#   - Binance：contractType 含 TRADIFI（据二手资料为 TRADIFI_PERPETUAL，来源方观点；本环境访问 Binance API 返回 451，未直接核验）；
#   - Bitget：isRwa = YES（已核验：AAPL 为 YES、BTC 为 NO）；
#   - underlyingType 为 EQUITY / STOCK / COMMODITY / TRADFI：模型推断的兜底。
TRADFI_MARKERS = {
    "instCategory": ("!1",),
    "hip3": ("TRUE",),
    "contractType": ("*TRADIFI*",),
    "isRwa": ("YES",),                       # Bitget：股票等 RWA 合约 isRwa = "YES"（已核验，2026-12-03）
    "underlyingType": ("EQUITY", "STOCK", "COMMODITY", "TRADFI"),
}


def symbol_of(pair: str) -> str:
    return str(pair).split("/")[0].upper()


def symbol_aliases(pair: str) -> set:
    """个股事件匹配用的代码：交易对的基础币，以及去掉 HIP-3 部署方前缀后的代码（XYZ-TSLA → TSLA）。"""
    b = symbol_of(pair)
    return {b, b.split("-")[-1]}


def norm_symbol(s: str) -> str:
    """个股事件用的代码写法：大写、去掉点和斜杠等符号（BRK.B → BRKB）。"""
    return re.sub(r"[^A-Z0-9]", "", str(s).upper())


def event_symbols(pair: str, cls: dict | None = None) -> set:
    """v2.30：个股事件匹配用的代码集合 = symbol_aliases（含去掉 HIP-3 前缀）+ 去符号写法 + 类别 event_aliases 的映射。"""
    names = {norm_symbol(n) for n in symbol_aliases(pair)}
    al = {norm_symbol(k): norm_symbol(v) for k, v in ((cls or {}).get("event_aliases") or {}).items()}
    return names | {al[n] for n in names if n in al}


def merge_params(base: dict, params: dict, cls_name: str = "") -> dict:
    """把类别参数并进框架参数；只允许更严格，否则 ValueError。"""
    out = dict(base)
    for k, v in (params or {}).items():
        if k not in STRICTER:
            raise ValueError(f"资产类别 {cls_name}：参数 {k} 不能按类别覆盖；可覆盖：{sorted(STRICTER)}")
        v = float(v)
        if base.get(k) is None:                    # v2.23：框架没有设定（关闭或必须由用户设定）：类别设定的值就是更严格的
            out[k] = v
            continue
        b = float(base[k])
        if (STRICTER[k] == "le" and v > b + 1e-12) or (STRICTER[k] == "ge" and v < b - 1e-12):
            raise ValueError(f"资产类别 {cls_name}：{k}={v} 比框架设置 {b} 更宽松（类别参数只能更严格）")
        out[k] = v
    if out["stop_min_pct"] > out["stop_max_pct"]:
        raise ValueError(f"资产类别 {cls_name}：stop_min_pct {out['stop_min_pct']} > stop_max_pct {out['stop_max_pct']}")
    return out


def parse_classes(config: dict) -> dict:
    """配置 → {类别名: 完整设置}，并做结构校验（日历名、取值、交易对不能属于两个类别）。出错 ValueError。"""
    raw = (config or {}).get("fw_asset_classes") or {}
    if not isinstance(raw, dict):
        raise ValueError("fw_asset_classes 必须是对象")
    out, owner = {}, {}
    for name, c in raw.items():
        if not isinstance(c, dict):
            raise ValueError(f"资产类别 {name} 必须是对象")
        unknown = set(c) - set(CLASS_DEFAULTS)
        if unknown:
            raise ValueError(f"资产类别 {name} 含未知字段：{sorted(unknown)}")
        full = {**CLASS_DEFAULTS, **c}
        make_calendar(full["calendar"], **(full["calendar_params"] or {}))      # 日历名与参数无效时报错
        for k in ("entry_after_open_min", "entry_before_close_min", "flat_before_close_min", "flat_before_gap_min",
                  "events_max_age_days", "event_before_min", "event_after_min"):
            if float(full[k]) < 0:
                raise ValueError(f"资产类别 {name}：{k} 不能为负")
        for p in full["pairs"]:
            if p in owner:
                raise ValueError(f"交易对 {p} 同时属于资产类别 {owner[p]} 和 {name}")
            owner[p] = name
        for pat in full["exclude"]:
            re.compile(str(pat))                                  # 无效正则直接报错
        sc = full["closed_entry_risk_scale"]
        if sc is not None:
            if isinstance(sc, bool) or not isinstance(sc, (int, float)) or not 0 < float(sc) <= 1:
                raise ValueError(f"资产类别 {name}：closed_entry_risk_scale 必须是 null 或 (0, 1] 之间的数")
            if float(full["flat_before_close_min"]) > 0 or full["flat_before_gap"]:
                raise ValueError(f"资产类别 {name}：closed_entry_risk_scale 与 flat_before_close_min / flat_before_gap 冲突"
                                 "（休市时开的仓会被立刻平掉）；二选一")
        gf = full["closed_gap_floor_pct"]
        if gf is not None and (isinstance(gf, bool) or not isinstance(gf, (int, float)) or not 0 < float(gf) <= 50):
            raise ValueError(f"资产类别 {name}：closed_gap_floor_pct 必须是 null 或 (0, 50] 之间的百分数")
        al = full["event_aliases"]
        if not isinstance(al, dict) or not all(isinstance(k, str) and isinstance(v, str) and k and v for k, v in al.items()):
            raise ValueError(f"资产类别 {name}：event_aliases 必须是 {{\"合约代码\": \"股票代码\"}}")
        out[name] = full
    auto = [n for n, c in out.items() if c["auto_tradfi"]]
    if len(auto) > 1:
        raise ValueError(f"只能有一个资产类别打开 auto_tradfi，现在是 {auto}")
    return out


def excluded(cls: dict, pair: str) -> bool:
    """这个交易对在类别的排除名单里（默认名单 + 追加的正则）。"""
    names = symbol_aliases(pair)
    if cls.get("exclude_defaults", True) and names & set(DEFAULT_TRADFI_EXCLUDE):
        return True
    return any(re.fullmatch(str(p), n, re.IGNORECASE) for p in cls.get("exclude") or [] for n in names)


def auto_class(classes: dict, pair: str, market: dict | None, markers: dict | None = None) -> str | None:
    """auto_tradfi：交易所标为 TradFi、又不在排除名单里 → 打开 auto_tradfi 的那个类别；否则 None。"""
    for name, c in classes.items():
        if c["auto_tradfi"] and is_tradfi_market(market, markers) and not excluded(c, pair):
            return name
    return None


def blacklist_patterns(exclude=DEFAULT_TRADFI_EXCLUDE, prefixes=("",)) -> list[str]:
    """把排除名单写成 freqtrade pair_blacklist 的正则（全市场配置用：被排除的 TradFi 合约不进白名单）。"""
    body = "|".join(sorted(exclude))
    return [f"{p}({body})/.*" for p in prefixes]


def is_tradfi_market(market: dict | None, markers: dict | None = None) -> bool:
    """交易所元数据显示这是股票 / 商品等 TradFi 合约（ccxt market["info"] 里的原始字段）。"""
    info = (market or {}).get("info") or {}
    for field, pats in (markers or TRADFI_MARKERS).items():
        raw = info.get(field)
        if raw is None or raw == "":
            continue
        v = str(raw).upper()
        for pat in pats:
            pat = str(pat).upper()
            if (pat.startswith("!") and not fnmatchcase(v, pat[1:])) or (not pat.startswith("!") and fnmatchcase(v, pat)):
                return True
    return False


# ------------------------------------------------------------------ 个股事件文件
def _ts(s) -> datetime:
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=UTC)


_EV_CACHE: dict = {}


def load_equity_events(path: str) -> dict:
    """个股事件文件：
    {"generated_at": "2026-11-20T00:00:00Z",
     "events": [{"symbol": "TSLA", "time_utc": "2027-01-28T21:00:00Z", "type": "earnings"}, ...]}
    返回 {"error", "generated_at", "events": [(symbol, time, type, (first_seen, dropped_after))]}；按修改时间缓存。
    v2.31：快照合成的历史文件带 first_seen（第一次出现在日历里的时间）和 dropped_after（之后从日历里消失，例如改期），
    回测只在当时可见的时段生效；没有这两个字段的事件一直有效。"""
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return {"error": "事件文件不存在", "events": []}
    hit = _EV_CACHE.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        data = json.load(open(path, encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("events"), list):
            raise ValueError("缺少 events 列表")
        evs = [(norm_symbol(e["symbol"]), _ts(e["time_utc"]), str(e.get("type") or "event"),
                (_ts(e["first_seen"]) if e.get("first_seen") else None,          # v2.31：快照历史（按当时可见）
                 _ts(e["dropped_after"]) if e.get("dropped_after") else None))
               for e in data["events"]]
        info = {"error": None, "generated_at": _ts(data["generated_at"]), "events": evs, "mtime": mt}
    except (OSError, ValueError, KeyError, TypeError) as e:
        info = {"error": f"事件文件无效：{type(e).__name__}", "events": []}
    _EV_CACHE[path] = (mt, info)
    return info


def events_status(cls: dict, now: datetime) -> tuple[str | None, list]:
    """（问题, 事件列表）。问题：未配置 / 不存在 / 无效 / 过期；没有问题为 None。"""
    f = cls.get("events_file") or os.environ.get("S03_EQUITY_EVENTS_FILE", "")   # v2.30：配置为空时读环境变量
    if not f:
        return "未配置个股事件文件", []
    info = load_equity_events(f)
    if info["error"]:
        return info["error"], []
    if now - info["generated_at"] > timedelta(days=float(cls["events_max_age_days"])):
        return "个股事件文件过期", info["events"]
    return None, info["events"]


def event_end(cls: dict, t: datetime, cal=None) -> datetime:
    """事件后的禁止开仓截止时间：t + event_after_min。v2.31：允许休市开仓（closed_entry_risk_scale）时，事件若发生在休市时段，
    截止时间至少延续到下一次开盘后的开盘缓冲结束（盘后财报不能在盘后时段就进场）。"""
    end = t + timedelta(minutes=float(cls["event_after_min"]))
    if cal is not None and cls.get("closed_entry_risk_scale") is not None:
        st = cal.status(t)
        if not st.is_open and st.next_open is not None:
            end = max(end, st.next_open + timedelta(minutes=float(cls["entry_after_open_min"])))
    return end


def event_hit(cls: dict, events: list, symbol, now: datetime, before_only: bool = False, cal=None):
    """now 落在某个事件的 [t − before, 截止时间] 内时返回 (类型, 时间)；before_only 时只看还没发生的事件。
    symbol 可以是一个代码或代码集合（event_symbols）。cal：交易日历（v2.31，用于休市事件的截止时间）。"""
    syms = {norm_symbol(symbol)} if isinstance(symbol, str) else {norm_symbol(x) for x in symbol}
    b = timedelta(minutes=float(cls["event_before_min"]))
    for ev in events:
        sym, t, typ = ev[0], ev[1], ev[2]
        if sym not in syms:
            continue
        seen, dropped = ev[3] if len(ev) > 3 else (None, None)
        if (seen is not None and now < seen) or (dropped is not None and now > dropped):
            continue                                              # 当时还看不到，或已经从日历里撤掉（改期）
        if t - b <= now <= (t if before_only else event_end(cls, t, cal)):
            return typ, t
    return None


# ------------------------------------------------------------------ 时段规则
def entry_block(cls: dict, cal, now: datetime) -> str | None:
    """按交易时段判断能不能新开仓：休市、开盘缓冲、收盘缓冲（含收盘前要平仓的那段）。返回原因或 None。
    v2.30：closed_entry_risk_scale 有值时休市不拦截（由 session_risk_scale 降低单笔风险）。"""
    st = cal.status(now)
    if not st.is_open:
        if cls.get("closed_entry_risk_scale") is None:
            return "休市"
        # v2.31：休市可开仓时，开盘 / 收盘缓冲两侧对称：开盘前、收盘后同样长的时间也不开仓
        if st.next_open is not None and st.next_open - now < timedelta(minutes=float(cls["entry_after_open_min"])):
            return "开盘前缓冲"
        pc = cal.prev_close(now) if hasattr(cal, "prev_close") else None
        if pc is not None and now - pc < timedelta(minutes=float(cls["entry_before_close_min"])):
            return "收盘后缓冲"
        return None
    if st.minutes_since_open is not None and st.minutes_since_open < float(cls["entry_after_open_min"]):
        return "开盘缓冲"
    if st.minutes_to_close is not None:
        guard = max(float(cls["entry_before_close_min"]), float(cls["flat_before_close_min"]))
        if cls["flat_before_gap"] and st.gap_after_close_days > 1:
            guard = max(guard, float(cls["flat_before_gap_min"]))
        if st.minutes_to_close <= guard:
            return "收盘缓冲"
    return None


def sizing_distance(cls: dict | None, scale: float, stop_dist: float) -> float:
    """v2.31：定仓用的距离。休市开仓（scale < 1）且设了 closed_gap_floor_pct 时，至少按这个跳空幅度算（开盘跳空可能越过止损）。"""
    gf = (cls or {}).get("closed_gap_floor_pct")
    if scale < 1.0 and gf is not None:
        return max(stop_dist, float(gf) / 100)
    return stop_dist


def session_risk_scale(cls: dict, cal, now: datetime) -> float:
    """v2.30：新开仓的单笔风险系数：标的在交易时段内 = 1；休市且设了 closed_entry_risk_scale = 该值；否则 1（休市已被 entry_block 拦截）。"""
    sc = cls.get("closed_entry_risk_scale")
    if sc is None or cal.status(now).is_open:
        return 1.0
    return float(sc)


def session_exit(cls: dict, cal, now: datetime) -> str | None:
    """持仓的时段离场：fw_session_close（每日收盘前）/ fw_session_gap（长假前或已经身处长休市）。"""
    st = cal.status(now)
    if st.is_open and st.minutes_to_close is not None:
        if float(cls["flat_before_close_min"]) > 0 and st.minutes_to_close <= float(cls["flat_before_close_min"]):
            return "fw_session_close"
        if cls["flat_before_gap"] and st.gap_after_close_days > 1 and st.minutes_to_close <= float(cls["flat_before_gap_min"]):
            return "fw_session_gap"
    if not st.is_open and st.next_open is not None:
        if float(cls["flat_before_close_min"]) > 0:
            return "fw_session_close"                       # 本该收盘前平掉（例如机器人当时没在运行）
        if cls["flat_before_gap"] and st.next_open - now > timedelta(hours=24):
            return "fw_session_gap"
    return None
