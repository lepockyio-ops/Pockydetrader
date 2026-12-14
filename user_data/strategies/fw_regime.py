"""行情状态（v2.35）：在信息层和策略层之间判断当前是上涨、下跌还是震荡。只依赖 pandas，框架调用。

做法（所有阈值都是示例值，未经数据验证）：
  - 周期：已收盘的日线。D 日的状态在 D 日日线收盘后才生效（merge_informative_pair 对齐），没有前视。
  - 参考标的：加密货币看同计价币的 BTC 永续（全市场方向，用户设定）；归入资产类别的交易对（例如美股永续）看它自己。
  - 当天的“原始状态”：
      上涨 = 收盘 > EMA50，且 EMA50 比 5 天前高，且 ADX(14) ≥ 20
      下跌 = 收盘 < EMA50，且 EMA50 比 5 天前低，且 ADX(14) ≥ 20
      震荡 = 其余情况（ADX < 20，或价格与均线方向不一致）
  - 确认：原始状态连续 confirm_days（2）天相同才切换，否则沿用之前的状态，避免在均线附近来回跳。
  - 未知：日线不够（前 ema + 3 × adx_period 天）或取不到参考标的日线时为 NaN。

给策略的列（框架在 populate_entry_trend 之前加到每个交易对的数据框，所有策略都能读）：
  regime   1 上涨 / -1 下跌 / 0 震荡 / NaN 未知

配置（freqtrade 配置文件 "fw_regime"，用户设定；下面是默认值）：
  "fw_regime": {
    "gate": false,                         # false = 只算不拦（默认）；true = 按 allow 清掉不允许的方向的信号
    "allow": {"up": ["long"], "down": ["short"], "range": ["long", "short"]},   # gate 打开时各状态允许的方向（示例值）
    "unknown": "block",                    # gate 打开时状态未知怎么办：block 不开仓 / allow 照常
    "crypto_reference": "btc",             # 加密货币看 btc 还是 pair（自己）
    "ema": 50, "slope_days": 5, "adx_period": 14, "adx_min": 20, "confirm_days": 2
  }
打开 gate 等于改了交易规则，回测对比时是一次新的研究尝试，要登记。

v2.36：策略槽位与按行情改参数（用户设定 2026-12-11：震荡一套策略、趋势一套策略；上涨下跌逻辑相同，只改参数）
  "fw_regime": {
    "slots": {"up": "trend", "down": "trend", "range": null},   # 每种状态由哪个槽位的策略开仓；null = 空置（不开新仓）
    "params": {
      "enabled": true,
      "unknown": "base",                   # 状态未知：base 用策略原值 / skip 不开仓
      "up":   {"strategy": {"target_r": 4.0}},
      "down": {"strategy": {"target_r": 2.5}, "risk_scale": 0.75}
    }
  }
  - 策略用类属性 regime_slot 声明自己属于哪个槽位（MartinLukPullback = "trend"）。slots 设定后，只有当前状态的槽位
    等于 regime_slot 的信号会保留。现在一个机器人只跑一个策略；震荡策略准备好后再加多策略路由。
  - 策略用 regime_params 声明哪些参数可以按行情改（base 原值、类型、范围）；params 里写了未声明的键或越界，启动报错。
  - 入场参数按信号那根 K 线的状态取值；开仓时的状态写进入场计划（g=），离场参数和 risk_scale 按它取值，持仓期间不变。
  - 震荡不调参数（params 不接受 range）；进入震荡后已有持仓按开仓时的止盈止损走完（用户选择方案 A）。

v2.39：两级趋势定义（全系统只用这一套）
  - 市场层：上面的 regime（加密货币看 BTC 日线 EMA50 + ADX）。
  - 单币层：regime_asset（交易对自己的日线：收盘 > EMA50 > EMA150 = leading 1；收盘 < EMA50 < EMA150 = lagging -1；
    其余 neutral 0；EMA150 还没有值时 NaN）。参数 "fw_regime": {"asset": {"fast": 50, "slow": 150}}（示例值）。
    入场计划记 a=（l / n / g / ?），复盘按它拆分；选币选股 fw_selection 的 trend 规则用同一个分桶。

v2.46（用户决定 2026-12-12，全量审核 A8 / A9 / A11）
  - 波动维度（A8）：参考标的日线 ATR(14) ÷ 收盘价，在过去 lookback（365）天里的百分位 ≥ high_pct（0.7）= 高波动，
    否则低波动（示例值，未经数据验证）。和方向组合成 6 种状态（上涨 / 下跌 / 震荡 × 高 / 低波动）。
    每根 K 线带 regime_vol 列（1 高 / 0 低 / NaN 未知），入场计划记 v=（h / l / ?），复盘按它拆分。
    "fw_regime": {"vol": {"atr": 14, "lookback": 365, "high_pct": 0.7, "risk_scale": {"high": 1.0, "low": 1.0}}}
    risk_scale 按开仓时的波动缩小单笔风险，只能在 (0, 1] 之间（用户设定；默认 1.0 = 不缩放，不改变交易行为）。
  - 按资产类别指定参考标的（A9）："class_reference": {"us_equity": "QQQ/USDT:USDT"}：这一类的行情状态和波动看这个合约，
    不看个股自己。没写的类别仍看自己。参考合约的日线由框架固定订阅。
  - 状态切换提醒（A11）："notify": true（默认）：实盘 / dry-run 里参考标的的状态（方向或波动）变了，
    写一行到 user_data/logs/fw_regime_events.jsonl（监控读它转给 agent），同时 freqtrade 发一条消息（配置了 Telegram 时收到）。

v2.49（全量审核 A7）
  - 市场广度：同类别（加密货币 / 美股永续）白名单里，单币趋势分桶（asset）为领先、落后的占比。领先 ≥ 30% 且落后 < 30% = broad_up，
    落后 ≥ 30% 且领先 < 30% = broad_down，其余 mixed；能分类的少于 5 个为未知（示例值，未经数据验证）。
    每根 K 线带 regime_breadth 列（1 / 0 / -1 / NaN），入场计划记 b=（u / m / d / ?），复盘按它拆分。
    "fw_regime": {"breadth": {"long_min": 0.3, "short_min": 0.3, "min_universe": 5, "combine": false}}
    combine = true 时广度参与行情状态：上涨但广度不是 broad_up、下跌但广度不是 broad_down → 改判为震荡（会改变槽位和 gate 的结果）。
    默认 false：只记录，交易行为不变（用户决定 2026-12-12）。
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

UP, RANGE, DOWN = 1, 0, -1
NAMES = {UP: "up", RANGE: "range", DOWN: "down"}
COLUMNS = ("regime",)
SIDES = ("long", "short")

DEFAULTS = {
    "gate": False,
    "allow": {"up": ["long"], "down": ["short"], "range": ["long", "short"]},
    "unknown": "block",
    "crypto_reference": "btc",
    "ema": 50,
    "slope_days": 5,
    "adx_period": 14,
    "adx_min": 20.0,
    "confirm_days": 2,
    "slots": None,        # v2.36：策略槽位，例如 {"up": "trend", "down": "trend", "range": null}；None = 不按槽位过滤
    "params": None,       # v2.36：按行情改参数，见 params_settings()；None = 关闭
    # v2.39：单币趋势分桶（第二级，看交易对自己的日线）：收盘 > EMA fast > EMA slow = leading（1），
    # 收盘 < EMA fast < EMA slow = lagging（-1），其余 neutral（0）。来自 ML05（Martin Luk 的 Leading / Lagging 名单）；示例值。
    # 每根 K 线带 regime_asset 列，入场计划记 a=；选币选股（fw_selection）的 trend 规则也用它。
    "asset": {"fast": 50, "slow": 150},
    # v2.46：波动维度（A8）、按资产类别的参考标的（A9）、状态切换提醒（A11），见文件开头
    "vol": {"atr": 14, "lookback": 365, "high_pct": 0.7, "risk_scale": {"high": 1.0, "low": 1.0}},
    "class_reference": {},
    "notify": True,
    # v2.49：市场广度（全量审核 A7），见文件开头
    "breadth": {"long_min": 0.3, "short_min": 0.3, "min_universe": 5, "combine": False},
}
BREADTH_NAMES = {1: "broad_up", 0: "mixed", -1: "broad_down"}
VOL_NAMES = {1: "high", 0: "low"}
ASSET_NAMES = {1: "leading", 0: "neutral", -1: "lagging"}
STATES = ("up", "down", "range")
PARAM_STATES = ("up", "down")          # 用户设定（2026-12-11）：震荡不调参数，只由槽位决定开不开新仓
PARAMS_DEFAULTS = {"enabled": False, "unknown": "base"}


def _pos_int(v, name: str, lo: int = 1) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < lo:
        raise ValueError(f"fw_regime.{name} 必须是 ≥ {lo} 的整数")
    return v


def settings(config: dict | None) -> dict:
    """合并并校验 fw_regime 配置。取值无效时报错：不能带着无效设置运行，研究也不能悄悄跑错方案。"""
    raw = (config or {}).get("fw_regime") or {}
    if not isinstance(raw, dict):
        raise ValueError("fw_regime 必须是 JSON 对象")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"fw_regime 含未知参数：{sorted(unknown)}")
    st = {**DEFAULTS, **raw}
    if not isinstance(st["gate"], bool):
        raise ValueError("fw_regime.gate 必须是 true / false")
    allow = st["allow"]
    if not isinstance(allow, dict) or set(allow) - set(NAMES.values()):
        raise ValueError("fw_regime.allow 只能含 up / down / range")
    allow = {**DEFAULTS["allow"], **allow}
    for k, v in allow.items():
        if not isinstance(v, list) or any(s not in SIDES for s in v):
            raise ValueError(f"fw_regime.allow.{k} 必须是 long / short 组成的列表")
    st["allow"] = allow
    if st["unknown"] not in ("block", "allow"):
        raise ValueError("fw_regime.unknown 必须是 block 或 allow")
    if st["crypto_reference"] not in ("btc", "pair"):
        raise ValueError("fw_regime.crypto_reference 必须是 btc 或 pair")
    _pos_int(st["ema"], "ema", 2)
    _pos_int(st["slope_days"], "slope_days")
    _pos_int(st["adx_period"], "adx_period", 2)
    _pos_int(st["confirm_days"], "confirm_days")
    a = st["adx_min"]
    if isinstance(a, bool) or not isinstance(a, (int, float)) or not 0 <= a <= 100:
        raise ValueError("fw_regime.adx_min 必须是 0–100 之间的数")
    sl = st["slots"]
    if sl is not None:
        if not isinstance(sl, dict) or set(sl) - set(STATES):
            raise ValueError("fw_regime.slots 只能含 up / down / range")
        if any(v is not None and (not isinstance(v, str) or not v.strip()) for v in sl.values()):
            raise ValueError("fw_regime.slots 的值必须是槽位名或 null（空置）")
        st["slots"] = {k: sl.get(k) for k in STATES}       # 没写的状态 = 空置
    st["params"] = params_settings(st["params"])
    a = st["asset"]
    if not isinstance(a, dict) or set(a) - set(DEFAULTS["asset"]):
        raise ValueError("fw_regime.asset 只能含 fast / slow")
    a = {**DEFAULTS["asset"], **a}
    _pos_int(a["fast"], "asset.fast", 2)
    _pos_int(a["slow"], "asset.slow", 3)
    if a["fast"] >= a["slow"] or a["slow"] > 400:
        raise ValueError("fw_regime.asset.fast 必须小于 slow，slow ≤ 400")
    st["asset"] = a
    v = st["vol"]
    if not isinstance(v, dict) or set(v) - set(DEFAULTS["vol"]):
        raise ValueError("fw_regime.vol 只能含 atr / lookback / high_pct / risk_scale")
    v = {**DEFAULTS["vol"], **v}
    _pos_int(v["atr"], "vol.atr", 2)
    _pos_int(v["lookback"], "vol.lookback", 20)
    hp = v["high_pct"]
    if isinstance(hp, bool) or not isinstance(hp, (int, float)) or not 0 < hp < 1:
        raise ValueError("fw_regime.vol.high_pct 必须在 (0, 1) 之间")
    rs = v["risk_scale"]
    if not isinstance(rs, dict) or set(rs) - set(VOL_NAMES.values()):
        raise ValueError("fw_regime.vol.risk_scale 只能含 high / low")
    rs = {**DEFAULTS["vol"]["risk_scale"], **rs}
    for k, x in rs.items():
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not 0 < x <= 1:
            raise ValueError(f"fw_regime.vol.risk_scale.{k} 必须在 (0, 1] 之间（只能减仓，用户设定）")
    v["risk_scale"] = {k: float(x) for k, x in rs.items()}
    st["vol"] = v
    cr = st["class_reference"]
    if not isinstance(cr, dict) or any(not isinstance(k, str) or not isinstance(x, str) or "/" not in x for k, x in cr.items()):
        raise ValueError("fw_regime.class_reference 必须是 {资产类别: 交易对}，例如 {\"us_equity\": \"QQQ/USDT:USDT\"}")
    if not isinstance(st["notify"], bool):
        raise ValueError("fw_regime.notify 必须是 true / false")
    b = st["breadth"]
    if not isinstance(b, dict) or set(b) - set(DEFAULTS["breadth"]):
        raise ValueError("fw_regime.breadth 只能含 long_min / short_min / min_universe / combine")
    b = {**DEFAULTS["breadth"], **b}
    for k in ("long_min", "short_min"):
        x = b[k]
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not 0 < x < 1:
            raise ValueError(f"fw_regime.breadth.{k} 必须在 (0, 1) 之间")
        b[k] = float(x)
    _pos_int(b["min_universe"], "breadth.min_universe", 2)
    if not isinstance(b["combine"], bool):
        raise ValueError("fw_regime.breadth.combine 必须是 true / false")
    st["breadth"] = b
    return st


def params_settings(raw) -> dict:
    """fw_regime.params：{"enabled", "unknown": base | skip, "up" / "down": {"strategy": {…}, "risk_scale": (0, 1]}}。
    策略参数的键、类型和范围由策略的 regime_params 声明，在 check_params() 里核对。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("fw_regime.params 必须是 JSON 对象")
    bad = set(raw) - set(PARAMS_DEFAULTS) - set(PARAM_STATES)
    if "range" in bad:
        raise ValueError("fw_regime.params 不接受 range：震荡不调参数，用 slots 或 allow 决定开不开新仓")
    if bad:
        raise ValueError(f"fw_regime.params 含未知参数：{sorted(bad)}")
    st = {**PARAMS_DEFAULTS, **{k: raw[k] for k in PARAMS_DEFAULTS if k in raw}}
    if not isinstance(st["enabled"], bool):
        raise ValueError("fw_regime.params.enabled 必须是 true / false")
    if st["unknown"] not in ("base", "skip"):
        raise ValueError("fw_regime.params.unknown 必须是 base 或 skip")
    for k in PARAM_STATES:
        o = raw.get(k) or {}
        if not isinstance(o, dict) or set(o) - {"strategy", "risk_scale"}:
            raise ValueError(f"fw_regime.params.{k} 只能含 strategy / risk_scale")
        strat = o.get("strategy") or {}
        if not isinstance(strat, dict):
            raise ValueError(f"fw_regime.params.{k}.strategy 必须是 JSON 对象")
        rs = o.get("risk_scale", 1.0)
        if isinstance(rs, bool) or not isinstance(rs, (int, float)) or not 0 < rs <= 1:
            raise ValueError(f"fw_regime.params.{k}.risk_scale 必须在 (0, 1] 之间（只能减仓，用户设定）")
        st[k] = {"strategy": dict(strat), "risk_scale": float(rs)}
    return st


def check_params(st: dict, spec: dict) -> None:
    """核对 params 里的策略参数：只能是策略 regime_params 声明过的键，类型和范围要对。取值无效时报错。"""
    p = st["params"]
    for state in PARAM_STATES:
        for k, v in p[state]["strategy"].items():
            if k not in spec:
                raise ValueError(f"fw_regime.params.{state}.strategy.{k}：策略没有声明这个参数（可改的：{sorted(spec)}）")
            d = spec[k]
            if "choices" in d:
                if v not in d["choices"]:
                    raise ValueError(f"fw_regime.params.{state}.strategy.{k} 必须是 {d['choices']} 之一")
                continue
            t = d.get("type", float)
            ok = (isinstance(v, int) and not isinstance(v, bool)) if t is int else \
                (isinstance(v, (int, float)) and not isinstance(v, bool))
            if not ok or not d.get("min", -math.inf) <= v <= d.get("max", math.inf):
                raise ValueError(f"fw_regime.params.{state}.strategy.{k} 必须是 {t.__name__}，"
                                 f"在 {d.get('min')}–{d.get('max')} 之间")


def state_name(v) -> str | None:
    """regime 数值 → up / down / range；未知（NaN / None）→ None。"""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return NAMES.get(int(v))


def param_value(st: dict, spec: dict, name: str, state: str | None):
    """某个状态下参数的取值：params 打开且这个状态写了覆盖值就用覆盖值，否则用策略原值（base）。"""
    base = spec[name]["base"]
    p = st["params"]
    if not p["enabled"] or state not in PARAM_STATES:
        return base
    return p[state]["strategy"].get(name, base)


def risk_scale(st: dict, state: str | None) -> float:
    p = st["params"]
    if not p["enabled"] or state not in PARAM_STATES:
        return 1.0
    return p[state]["risk_scale"]


def warmup_days(st: dict) -> int:
    """状态从第几根日线起才算“已知”：EMA 与 ADX（Wilder 平滑）都要足够的历史才稳定。"""
    return int(st["ema"] + 3 * st["adx_period"])


def adx(daily: pd.DataFrame, n: int = 14) -> pd.Series:
    """Wilder ADX（与 TA-Lib 同一定义：+DM / -DM、真实波幅，按 1/n 平滑）。"""
    h, lo, c = daily["high"].astype(float), daily["low"].astype(float), daily["close"].astype(float)
    up, dn = h.diff(), -lo.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=daily.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=daily.index)
    tr = pd.concat([h - lo, (h - c.shift()).abs(), (lo - c.shift()).abs()], axis=1).max(axis=1)
    tr.iloc[0] = np.nan
    a = 1.0 / n
    atr = tr.ewm(alpha=a, adjust=False, ignore_na=True).mean()
    pdi = 100 * pdm.where(tr.notna()).ewm(alpha=a, adjust=False, ignore_na=True).mean() / atr
    mdi = 100 * mdm.where(tr.notna()).ewm(alpha=a, adjust=False, ignore_na=True).mean() / atr
    s = (pdi + mdi).replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / s
    return dx.ewm(alpha=a, adjust=False, ignore_na=True).mean()


def raw_state(daily: pd.DataFrame, st: dict) -> pd.Series:
    """每根日线收盘时的原始状态（1 / 0 / -1，历史不够为 NaN），未经确认。"""
    c = daily["close"].astype(float)
    ema = c.ewm(span=st["ema"], adjust=False).mean()
    slope = ema - ema.shift(st["slope_days"])
    strong = adx(daily, st["adx_period"]) >= st["adx_min"]
    up = (c > ema) & (slope > 0) & strong
    down = (c < ema) & (slope < 0) & strong
    out = pd.Series(np.where(up, UP, np.where(down, DOWN, RANGE)), index=daily.index, dtype=float)
    out.iloc[: warmup_days(st)] = np.nan
    return out


def confirm(raw: pd.Series, n: int) -> pd.Series:
    """原始状态连续 n 天相同才切换；之前沿用旧状态。遇到未知（NaN）重新开始。"""
    vals = raw.to_numpy(dtype=float)
    out = np.full(len(vals), np.nan)
    cur, run_val, run = math.nan, math.nan, 0
    for i, v in enumerate(vals):
        if math.isnan(v):
            cur, run_val, run = math.nan, math.nan, 0
            continue
        run = run + 1 if v == run_val else 1
        run_val = v
        if run >= n:
            cur = v
        out[i] = cur
    return pd.Series(out, index=raw.index)


def daily_regime(daily: pd.DataFrame, st: dict) -> pd.DataFrame:
    """日线 → 每天收盘后的行情状态（列 regime）。daily 需要 date / open / high / low / close / volume。"""
    d = daily[["date", "open", "high", "low", "close", "volume"]].reset_index(drop=True).copy()
    d["regime"] = confirm(raw_state(d, st), st["confirm_days"])
    return d


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=int(n), adjust=False, min_periods=int(n)).mean()


def asset_bucket(close: pd.Series, fast: int, slow: int) -> pd.Series:
    """v2.39：单币趋势分桶（1 leading / 0 neutral / -1 lagging；慢线还没有值时 NaN）。只用当天及以前的收盘。"""
    c = close.astype(float)
    f, sl = ema(c, fast), ema(c, slow)
    b = pd.Series(0.0, index=c.index)
    b[(c > f) & (f > sl)] = 1.0
    b[(c < f) & (f < sl)] = -1.0
    return b.where(sl.notna())


def daily_asset(daily: pd.DataFrame, st: dict) -> pd.DataFrame:
    """交易对自己的日线 → 每天收盘后的趋势分桶（列名 regime，方便直接用 align 对齐）。"""
    d = daily[["date", "close"]].reset_index(drop=True).copy()
    d["regime"] = asset_bucket(d["close"], st["asset"]["fast"], st["asset"]["slow"])
    return d


def daily_breadth(dailies: dict, st: dict, eligible: dict | None = None) -> pd.DataFrame:
    """v2.49（A7）：同类别全部交易对的日线 → 每天收盘后的市场广度。
    领先（收盘 > EMA fast > EMA slow，同 regime_asset）占比 ≥ long_min 且落后占比 < short_min = broad_up（1）；
    落后占比 ≥ short_min 且领先占比 < long_min = broad_down（-1）；其余 mixed（0）；当天能分类的交易对少于 min_universe = NaN。
    返回列 date / lead / lag / n / regime（regime 列方便直接用 align 对齐）。只用当天及以前的收盘。
    eligible（v2.51，幸存者偏差）：{交易对: 以日期为索引的布尔序列}，当天为 False 的交易对不计入（回测按当时的成交额和上市天数）；
    均线仍按完整日线计算，只在计数时排除。"""
    a, b = st["asset"], st["breadth"]
    cols = {}
    for p, d in dailies.items():
        if d is None or d.empty or not {"date", "close"} <= set(d.columns):
            continue
        cols[p] = pd.Series(asset_bucket(d["close"].reset_index(drop=True), a["fast"], a["slow"]).to_numpy(),
                            index=pd.DatetimeIndex(d["date"]))
    if not cols:
        return pd.DataFrame(columns=["date", "lead", "lag", "n", "regime"])
    wide = pd.DataFrame(cols).sort_index()
    if eligible:
        wide = wide.where(_eligible_wide(eligible, wide))
    n = wide.notna().sum(axis=1)
    ok = n >= int(b["min_universe"])
    lead = ((wide == 1).sum(axis=1) / n.where(n > 0)).where(ok)
    lag = ((wide == -1).sum(axis=1) / n.where(n > 0)).where(ok)
    up = (lead >= b["long_min"]) & (lag < b["short_min"])
    dn = (lag >= b["short_min"]) & (lead < b["long_min"])
    reg = pd.Series(np.where(up, 1.0, np.where(dn, -1.0, 0.0)), index=wide.index).where(ok)
    return pd.DataFrame({"date": wide.index, "lead": lead.to_numpy(), "lag": lag.to_numpy(), "n": n.to_numpy(),
                         "regime": reg.to_numpy()}).reset_index(drop=True)


def _eligible_wide(eligible: dict, wide: pd.DataFrame) -> pd.DataFrame:
    """{交易对: 日期索引的布尔序列} → 与 wide 同形状的布尔表；没给的交易对全部为 True，缺的日期为 False。"""
    idx = pd.DatetimeIndex(wide.index)
    out = {}
    for p in wide.columns:
        e = eligible.get(p)
        if e is None:
            out[p] = np.ones(len(idx), dtype=bool)
            continue
        ei = pd.Series(np.asarray(e, dtype=bool), index=_naive_utc(pd.DatetimeIndex(e.index)))
        ei = ei[~ei.index.duplicated(keep="last")]
        out[p] = ei.reindex(_naive_utc(idx)).fillna(False).to_numpy(dtype=bool)
    return pd.DataFrame(out, index=wide.index)


def _naive_utc(idx: pd.DatetimeIndex) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(idx)
    return (idx.tz_convert("UTC").tz_localize(None) if idx.tz is not None else idx).as_unit("ns")


def breadth_name(v) -> str | None:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return BREADTH_NAMES.get(int(v))


def combine_breadth(regime, breadth) -> np.ndarray:
    """v2.49：breadth.combine 打开时，BTC 上涨但广度不是 broad_up、或 BTC 下跌但广度不是 broad_down → 改判为震荡。
    广度未知时保留原状态（不因为数据不够而改判）。"""
    r = np.asarray(regime, dtype=float).copy()
    b = np.asarray(breadth, dtype=float)
    known = ~np.isnan(b)
    r[known & (r == UP) & (b != 1)] = RANGE
    r[known & (r == DOWN) & (b != -1)] = RANGE
    return r


def vol_state(daily: pd.DataFrame, st: dict) -> pd.Series:
    """v2.46（A8）：每根日线收盘时的波动状态（1 高 / 0 低 / NaN 历史不够）。ATR% 在过去 lookback 天（含当天）里的百分位（中位秩）
    ≥ high_pct 为高波动。只用当天及以前的数据。"""
    v = st["vol"]
    h, lo, c = daily["high"].astype(float), daily["low"].astype(float), daily["close"].astype(float)
    tr = pd.concat([h - lo, (h - c.shift()).abs(), (lo - c.shift()).abs()], axis=1).max(axis=1)
    atr_pct = tr.ewm(alpha=1.0 / v["atr"], adjust=False, min_periods=v["atr"]).mean() / c
    n = int(v["lookback"])
    pct = atr_pct.rolling(n, min_periods=n).apply(lambda w: float(((w < w[-1]).sum() + 0.5 * (w == w[-1]).sum()) / len(w)),
                                                  raw=True)          # 中位秩：一直不变的波动 ≈ 0.5，不算高
    out = pd.Series(np.where(pct >= v["high_pct"], 1.0, 0.0), index=daily.index)
    return out.where(pct.notna())


def daily_vol(daily: pd.DataFrame, st: dict) -> pd.DataFrame:
    """参考标的日线 → 每天收盘后的波动状态（列名 regime，方便直接用 align 对齐）。"""
    d = daily[["date", "high", "low", "close"]].reset_index(drop=True).copy()
    d["regime"] = vol_state(d, st)
    return d


def vol_name(v) -> str | None:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return VOL_NAMES.get(int(v))


def vol_risk_scale(st: dict, name: str | None) -> float:
    """开仓时的波动对应的单笔风险系数（v2.46）；未知或没记录时 1.0。"""
    return st["vol"]["risk_scale"].get(name, 1.0) if name else 1.0


def vol_warmup_days(st: dict) -> int:
    return int(st["vol"]["lookback"] + st["vol"]["atr"])


def asset_name(v) -> str | None:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return ASSET_NAMES.get(int(v))


def align(dates: pd.Series, reg: pd.DataFrame, timeframe: str) -> np.ndarray:
    """把日线状态对齐到策略周期的 K 线（与 freqtrade merge_informative_pair 同一规则，没有前视）：
    D 日日线在 D+1 00:00 收盘，从“收盘时刻 = D+1 00:00”的那根策略 K 线（开盘时间 D+1 00:00 − 周期）起可用。
    用 merge_asof 实现，短数据框（不跨日）也能对齐。"""
    from freqtrade.exchange import timeframe_to_seconds
    tf = pd.Timedelta(seconds=timeframe_to_seconds(timeframe))
    if tf > pd.Timedelta(days=1):
        raise ValueError("行情状态按日线判断，策略周期不能长于 1 天")
    left = pd.DataFrame({"date": pd.to_datetime(dates, utc=True).astype("datetime64[ns, UTC]"), "_i": range(len(dates))})
    right = pd.DataFrame({"avail": (pd.to_datetime(reg["date"], utc=True) + pd.Timedelta(days=1) - tf).astype("datetime64[ns, UTC]"),
                          "regime": reg["regime"].to_numpy(dtype=float)}).sort_values("avail")
    m = pd.merge_asof(left.sort_values("date"), right, left_on="date", right_on="avail", direction="backward")
    return m.sort_values("_i")["regime"].to_numpy(dtype=float)


def allowed(state: float, is_short: bool, st: dict) -> bool:
    """gate 打开时，这个状态下这个方向能不能开仓。"""
    side = "short" if is_short else "long"
    if state is None or (isinstance(state, float) and math.isnan(state)):
        return st["unknown"] == "allow"
    return side in st["allow"][NAMES[int(state)]]


def slot_allows(state: float, slot: str | None, st: dict) -> bool:
    """slots 设定时：当前状态的槽位是不是这个策略（slot）。空置（null）= 不开新仓；状态未知按 unknown。"""
    name = state_name(state)
    if name is None:
        return st["unknown"] == "allow"
    return slot is not None and st["slots"][name] == slot
