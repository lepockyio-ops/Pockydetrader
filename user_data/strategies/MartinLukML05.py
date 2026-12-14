"""MartinLukML05：按知识库 ML05（Martin Luk 访谈与直播字幕）复现他的完整操作流程（v2.39，原分支草稿 v2.36）。

和 MartinLukPullback 是两个独立的策略，互不影响。**未经验证**：这是对他公开说法的机械化近似，不是他本人的系统；
没有跑过回测，没有通过本框架的研究判定。所有阈值都是示例值（"luk_ml05" 配置可改），每换一组值都是一次新的研究尝试，要登记。
规则与 ML05 原话的逐条对应见 docs/ML05_REPLICATION.md。

流程（多空镜像）：
1. 选股 / 选币（fw_selection.py，本策略默认打开）：流动性排名、日线 收盘 > EMA50 > EMA150、近期放量强势日、
   不追延伸、止损上限、广度、优先级。股票合约与加密货币同一套规则，只在同一资产类别内排名。
2. 日线背景（只用上一根已收盘日线）：EMA9 > EMA21 且 EMA21 上行（空单：反过来）。
3. 支撑区：日线 EMA9、EMA21、从近 60 天波段高点锚定的 AVWAP（空单：EMA9、EMA21、EMA50、从波段低点锚定的 AVWAP）。
   当天（UTC 日）到目前为止的最低价落在某条支撑线的 [−undercut, +touch] 范围内，算“下杀到支撑”。
4. 5 分钟触发：收盘突破前一根 5 分钟 K 线高点且收阳（空单：跌破前一根低点且收阴）。
5. 止损：优先当天最低价；距离超过 min(0.5 × ADR, 3%) 时改用触发 K 线和前一根的最低价；仍然太宽就不做。
6. 离场：+3R、+5R 各卖 15%；第一笔卖出后价格回到开仓价就全部离场（模拟保本）；价格曾到 +1R 之后，
   跌破上一根日线 EMA9 再减 0.25 × ADR 就全部离场（模拟“9 EMA 下方的硬止损”）；空单最多持有 3 天。
7. 仓位：沿用框架（单笔风险 ÷ 止损距离、总在险上限、弹性风险）。风险参数只能由用户改。

数据：5 分钟 K 线 + 日线。日线至少要覆盖回测起点前 startup_candle_count（300）天，EMA150 才有值；没有值时不开仓。
"""
from __future__ import annotations

import math
import os
import sys
from datetime import timedelta

import numpy as np
import pandas as pd
from pandas import DataFrame

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from framework_base import RESEARCH_RUNMODES, FrameworkStrategy  # noqa: E402
from fw_selection import align_daily, selection_settings  # noqa: E402

# 全部是示例值，未经数据验证（括号里是 ML05 对应的原话依据）
ML05_DEFAULTS = {
    "touch_tol": 0.5,          # 当天最低价 ≤ 支撑 × (1 + 0.5%) 算碰到（回到支撑附近）
    "undercut_tol": 2.0,       # 当天最低价 ≥ 支撑 × (1 − 2%)：允许小幅下破再收回（他喜欢 undercut 后收回）
    "slope_days": 5,           # EMA21 比 5 天前高（回撤到“上行”的均线）
    "avwap_lookback": 60,      # AVWAP 锚点：近 60 天的波段高点（他手动微调锚点，这里只能用机械规则近似）
    "adr_days": 20,            # ADR 天数（他的指标是 20 日 ADR%）
    "adr_frac": 0.5,           # 止损 ≤ 0.5 × ADR（原话）
    "max_stop_pct": 3.0,       # 且 ≤ 3%（原话：很少超过 2.5–3%）
    "trims": [[3.0, 0.15], [5.0, 0.15]],   # +3R / +5R 各卖 15%（原话：3R 或 5R 卖一部分，每次约 15%）
    "breakeven_after_trim": True,          # 第一笔卖出后回到开仓价离场
    "trail_after_r": 1.0,      # 价格曾到 +1R 后才启用 9 EMA 跟踪（避免入场当天在 EMA9 附近就被扫掉）
    "trail_buf_adr": 0.25,     # 跟踪线 = 日线 EMA9 − 0.25 × ADR（原话：硬止损放在 9 EMA 下方一点）
    "max_short_days": 3.0,     # 空单最多持有 3 天（原话：空单一般只拿 2–3 天）
}


def ml05_settings(config: dict | None) -> dict:
    raw = (config or {}).get("luk_ml05") or {}
    if not isinstance(raw, dict):
        raise ValueError("luk_ml05 必须是 JSON 对象")
    unknown = set(raw) - set(ML05_DEFAULTS)
    if unknown:
        raise ValueError(f"luk_ml05 含未知参数：{sorted(unknown)}")
    st = {**ML05_DEFAULTS, **raw}
    for k, v in st.items():
        if k == "trims":
            if not isinstance(v, list) or not all(isinstance(x, list) and len(x) == 2 and all(
                    isinstance(y, (int, float)) and not isinstance(y, bool) and y > 0 for y in x) for x in v):
                raise ValueError("luk_ml05.trims 必须是 [[R 倍数, 比例], ...]，都为正数")
            if sum(x[1] for x in v) >= 1:
                raise ValueError("luk_ml05.trims 的比例合计必须小于 1（剩余仓位用均线跟踪）")
        elif k == "breakeven_after_trim":
            if not isinstance(v, bool):
                raise ValueError("luk_ml05.breakeven_after_trim 必须是 true / false")
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < 0:
            raise ValueError(f"luk_ml05.{k} 必须是非负数")
    for k in ("slope_days", "avwap_lookback", "adr_days"):
        if st[k] < 2 or int(st[k]) != st[k]:
            raise ValueError(f"luk_ml05.{k} 必须是 ≥ 2 的整数")
    return st


def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def anchored_vwap(d: DataFrame, lookback: int, anchor: str = "high") -> pd.Series:
    """每天的 AVWAP：锚点是截至当天（含）近 lookback 天的最高价那天（anchor="low" 用最低价那天），
    从锚点那天累计到当天的 典型价 × 成交量 / 成交量。只用当天及以前的数据。"""
    tp = (d["high"] + d["low"] + d["close"]).astype(float).to_numpy() / 3
    v = d["volume"].astype(float).to_numpy()
    src = d[anchor].astype(float)
    pos = src.rolling(lookback, min_periods=lookback).apply(
        (lambda a: a.argmax()) if anchor == "high" else (lambda a: a.argmin()), raw=True)
    cpv = np.concatenate([[0.0], np.cumsum(tp * v)])
    cv = np.concatenate([[0.0], np.cumsum(v)])
    out = np.full(len(d), np.nan)
    for i, p in enumerate(pos.to_numpy()):
        if p == p:
            a = i - (lookback - 1) + int(p)
            den = cv[i + 1] - cv[a]
            if den > 0:
                out[i] = (cpv[i + 1] - cpv[a]) / den
    return pd.Series(out, index=d.index)


def ml05_daily(d: DataFrame, st: dict) -> DataFrame:
    """单个交易对的日线背景（列名以 d_ 开头），只用当天及以前的数据。"""
    d = d[["date", "open", "high", "low", "close", "volume"]].copy().reset_index(drop=True)
    c = d["close"].astype(float)
    e9, e21, e50 = _ema(c, 9), _ema(c, 21), _ema(c, 50)
    n = int(st["slope_days"])
    out = pd.DataFrame({"date": d["date"]})
    out["d_ema9"], out["d_ema21"], out["d_ema50"] = e9, e21, e50
    out["d_up"] = ((e9 > e21) & (e21 > e21.shift(n))).astype(float).where(e21.shift(n).notna())
    out["d_down"] = ((e9 < e21) & (e21 < e21.shift(n))).astype(float).where(e21.shift(n).notna())
    out["d_avwap_hi"] = anchored_vwap(d, int(st["avwap_lookback"]), "high")
    out["d_avwap_lo"] = anchored_vwap(d, int(st["avwap_lookback"]), "low")
    na = int(st["adr_days"])
    out["d_adr"] = (d["high"].astype(float) / d["low"].astype(float) - 1).rolling(na, min_periods=na).mean()
    return out


def _zone_hit(extreme: pd.Series, levels: list[pd.Series], st: dict, long: bool) -> pd.Series:
    """当天到目前为止的最低价（空单：最高价）是否落在某条支撑（阻力）线附近。"""
    t, u = st["touch_tol"] / 100, st["undercut_tol"] / 100
    hit = pd.Series(False, index=extreme.index)
    for lv in levels:
        if long:
            hit |= (extreme <= lv * (1 + t)) & (extreme >= lv * (1 - u))
        else:
            hit |= (extreme >= lv * (1 - t)) & (extreme <= lv * (1 + u))
    return hit.fillna(False)


class MartinLukML05(FrameworkStrategy):
    timeframe = "5m"
    # 日线要 300 天（EMA150 + 余量）。freqtrade 回测给 informative 日线也往前多取 startup_candle_count 根日线。
    startup_candle_count = 300
    can_short = True
    regime_slot = "trend"                                   # v2.39：趋势槽位（fw_regime.slots 用）
    # 风险设置沿用 MartinLukPullback（来源与限制见那边的注释）；改风险由用户用 fw_limits / fw_risk_scaling 覆盖。
    framework_params = {"max_position_leverage": 50, "risk_per_trade": 0.00406, "max_open_risk": 0.0203}
    risk_scaling = {"enabled": True, "max_dd_pct": 15}

    # ---------------------------------------------------------- 配置
    def ml05_settings(self) -> dict:
        return ml05_settings(getattr(self, "config", None))

    def selection_settings(self) -> dict:
        """本策略默认打开选股；配置里写 "fw_selection": {"enabled": false} 可以关掉（对比用）。框架在信号之后调用。"""
        cfg = dict(getattr(self, "config", None) or {})
        raw = dict(cfg.get("fw_selection") or {})
        raw.setdefault("enabled", True)
        cfg["fw_selection"] = raw
        return selection_settings(cfg)

    def _pair_enabled(self, pair: str | None) -> bool:
        if not pair:
            return False
        wl = ((getattr(self, "config", None) or {}).get("exchange") or {}).get("pair_whitelist") or []
        return pair in wl if wl else True

    # ---------------------------------------------------------- 指标
    def _daily_frame(self, pair: str) -> DataFrame | None:
        try:
            d = self.dp.get_pair_dataframe(pair, "1d")
        except Exception:                                   # noqa: BLE001
            return None
        if d is None or d.empty:
            return None
        return ml05_daily(d, self.ml05_settings())

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe.copy()
        day = pd.to_datetime(df["date"], utc=True).dt.floor("D")
        df["day_low"] = df.groupby(day)["low"].cummin()       # 当天（UTC）到这根为止的最低价
        df["day_high"] = df.groupby(day)["high"].cummax()
        daily = self._daily_frame(metadata.get("pair"))
        cols = ["d_ema9", "d_ema21", "d_ema50", "d_up", "d_down", "d_avwap_hi", "d_avwap_lo", "d_adr"]
        if daily is None:
            for c in cols:
                df[f"{c}_1d"] = np.nan
        else:
            m = align_daily(df, daily, self.timeframe)          # D 日的值在 D 日收盘后才可用
            for c in m.columns:
                df[c] = m[c].to_numpy()
        return df

    # ---------------------------------------------------------- 入场
    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe.copy()
        df["enter_long"], df["enter_short"], df["enter_tag"] = 0, 0, ""
        df["fw_stop"], df["fw_entry_cap"] = np.nan, np.nan
        pair = metadata.get("pair")
        if not self._pair_enabled(pair) or "d_ema9_1d" not in df:
            return df
        st = self.ml05_settings()
        c, o, h, lo = (df[k].astype(float) for k in ("close", "open", "high", "low"))
        adr = df["d_adr_1d"]
        cap = np.minimum(st["adr_frac"] * adr, st["max_stop_pct"] / 100)

        # 多：日线上行 + 当天下杀到支撑 + 5 分钟突破前一根高点
        zone_l = _zone_hit(df["day_low"], [df["d_ema9_1d"], df["d_ema21_1d"], df["d_avwap_hi_1d"]], st, True)
        trig_l = (c > h.shift(1)) & (c > o) & (df["volume"] > 0)
        lod_d = (c - df["day_low"]) / c
        bar_low = np.minimum(lo, lo.shift(1))
        bar_d = (c - bar_low) / c
        stop_l = pd.Series(np.where(lod_d <= cap, df["day_low"], np.where(bar_d <= cap, bar_low, np.nan)), index=df.index)
        long = df["d_up_1d"].eq(1) & zone_l & trig_l & stop_l.notna() & (stop_l < c)
        df.loc[long, ["enter_long", "enter_tag"]] = (1, "ml05_pullback_long")
        df.loc[long, "fw_stop"] = stop_l[long] * 0.999
        df.loc[long, "fw_entry_cap"] = c[long] * 1.001

        # 空：日线下行 + 当天反弹到阻力 + 5 分钟跌破前一根低点
        zone_s = _zone_hit(df["day_high"], [df["d_ema9_1d"], df["d_ema21_1d"], df["d_ema50_1d"], df["d_avwap_lo_1d"]],
                           st, False)
        trig_s = (c < lo.shift(1)) & (c < o) & (df["volume"] > 0)
        hod_d = (df["day_high"] - c) / c
        bar_high = np.maximum(h, h.shift(1))
        barh_d = (bar_high - c) / c
        stop_s = pd.Series(np.where(hod_d <= cap, df["day_high"], np.where(barh_d <= cap, bar_high, np.nan)), index=df.index)
        short = df["d_down_1d"].eq(1) & zone_s & trig_s & stop_s.notna() & (stop_s > c) & ~long
        df.loc[short, ["enter_short", "enter_tag"]] = (1, "ml05_pullback_short")
        df.loc[short, "fw_stop"] = stop_s[short] * 1.001
        df.loc[short, "fw_entry_cap"] = c[short] * 0.999
        return df                                           # 选股过滤由框架在 advise_entry 里做（v2.39）

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"], dataframe["exit_short"] = 0, 0
        return dataframe

    # ---------------------------------------------------------- 离场
    def take_profit_legs(self, trade):
        return [(float(r), float(f), f"ml05_trim_{r:g}R") for r, f in self.ml05_settings()["trims"]]

    def _trimmed(self, trade) -> bool:
        """第一笔分批是否已经成交：按实际数量判断（与框架分批止盈同一口径，允许 2% 取整误差）。"""
        legs = self.ml05_settings()["trims"]
        if not legs:
            return False
        first = sorted(legs)[0][1]
        init = float(trade.get_custom_data("init_amount") or trade.amount)
        return init > 0 and 1.0 - float(trade.amount) / init >= first * 0.98

    def _ml05_best(self, trade, current_time, current_rate, short: bool) -> float:
        """开仓以来的最优价，用来判断“曾到 +1R”（v2.51，去掉回测前视）。
        回测里 freqtrade 先用当前 K 线的最高 / 最低价更新 max_rate / min_rate，再按这根 K 线的开盘价调用 custom_exit：
        直接用 max_rate 等于在开盘时就知道了这根 K 线后来的高点。所以回测只用截至上一根 K 线的最优价（存在交易的
        custom data 里，按 K 线开盘时间更新）加上当前价；实盘 max_rate 只含已经发生的成交价，照旧使用。"""
        ext = getattr(trade, "min_rate", None) if short else getattr(trade, "max_rate", None)
        pick = min if short else max
        if self._runmode() not in RESEARCH_RUNMODES:
            return current_rate if ext is None else pick(ext, current_rate)
        key = str(current_time)
        prev_key = trade.get_custom_data("ml05_best_at")
        prev = trade.get_custom_data("ml05_best_prev")      # 截至上一根 K 线（不含当前）的最优价
        cur = trade.get_custom_data("ml05_best_cur")        # 截至当前 K 线（含它的高 / 低点）的最优价
        if prev_key != key:                                 # 进入新的一根 K 线：上一根的结果变成“已知”
            prev = cur if cur is not None else prev
            trade.set_custom_data("ml05_best_prev", prev)
            trade.set_custom_data("ml05_best_at", key)
        if ext is not None:
            trade.set_custom_data("ml05_best_cur", float(ext))
        known = [float(x) for x in (prev, current_rate) if x is not None]
        return pick(known)

    def strategy_exit(self, pair, trade, current_time, current_rate, last_row):
        st = self.ml05_settings()
        short = bool(trade.is_short)
        side = "short" if short else "long"
        if short and current_time - trade.open_date_utc >= timedelta(days=float(st["max_short_days"])):
            return "ml05_short_time"
        if st["breakeven_after_trim"] and self._trimmed(trade):
            if (current_rate >= trade.open_rate) if short else (current_rate <= trade.open_rate):
                return f"ml05_be_{side}"
        stop = trade.get_custom_data("stop_px")
        if stop is None or last_row is None or not math.isfinite(float(stop)):
            return None
        r = abs(trade.open_rate - float(stop))
        best = self._ml05_best(trade, current_time, current_rate, short)
        if r <= 0 or ((trade.open_rate - best) if short else (best - trade.open_rate)) < st["trail_after_r"] * r:
            return None
        ema, adr = last_row.get("d_ema9_1d"), last_row.get("d_adr_1d")
        if ema is None or adr is None or pd.isna(ema) or pd.isna(adr):
            return None
        buf = st["trail_buf_adr"] * float(adr)
        if short:
            return "ml05_trail_ema9_short" if current_rate > float(ema) * (1 + buf) else None
        return "ml05_trail_ema9_long" if current_rate < float(ema) * (1 - buf) else None
