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
}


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
    return st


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
