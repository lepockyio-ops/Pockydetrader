"""MartinLukPullback：趋势回踩代理策略（v2.23 起为默认系统策略）。

来源：你的策略交接文档与 Binance Demo dry-run 使用的版本（信号代码不变；44 笔 dry-run 交易可以用这份代码逐笔复现）。
**未经验证**：是对 Martin Luk 公开交易思路的近似，不是他本人的系统；没有通过本框架的研究判定，不代表有正期望。
外部审查（2026-12）发现的问题见 docs/REFERENCE.md 的“MartinLukPullback 审查结论”。

规则（全部是策略原有的值，未经数据验证）：
- 做多：日线收盘 > 50 日 SMA 且 SMA 比 5 天前高；上一根 1 小时 K 线回踩 20 小时均线（最低价 ≤ 均线、收盘 ≤ 均线 × 1.005），
  本根收盘重新站上均线、高于上一根最高价、收阳；止损 = 最近 4 根最低价 × 0.999；最差入场价 = 收盘 × 1.001。
- 做空：上面的镜像（日线下跌趋势、反弹到均线后跌回）。
- 离场：3R 目标（luk_3R_long / luk_3R_short）；其余由框架负责（止损、分批止盈不设、交易所端止损等）。

可选模式（v2.34，默认都关闭，不改变现有 dry-run / 实盘行为；打开任何一个都是一次新的研究尝试，要登记）：
- 退出模式 "luk_exit": {"mode": "V0" | "V1" | "V2" | "V3"}（ML02 登记的四个方案；规格见 STRATEGY.md A9）
  - V0（默认）：现行 3R 全部平仓。
  - V1 / V2 / V3：+3R 卖出 15%（take_profit_legs）；卖出成交后价格回到开仓价就全部离场（模拟保本，见下）；
    剩余仓位只在卖出之后出现的日线收盘跌破（空单：站上）跟踪线时离场。V1 用日线 EMA9，V2 用 EMA21，
    V3 在第一次检查时固定：最近 10 根已收盘日线中 ≥ 8 根收在 EMA9 之上（空单：之下）用 EMA9，否则 EMA21。
  - 模拟保本：框架不允许策略改交易所端止损，所以用 strategy_exit 在价格回到开仓价时市价离场；
    交易所端止损仍是原始止损。回测里在 1h K 线上判定，成交价可能差于开仓价。
- 入场背景 "luk_entry": {"mode": "proxy" | "daily_pullback"}（STRATEGY.md A4 L-A / S-A 的日线版代理）
  - proxy（默认）：现行日线趋势过滤（收盘 vs SMA50 及其 5 日斜率）。
  - daily_pullback：日线背景改为"强势后回撤到上行 EMA9–EMA21 区间"（空单：弱势后反弹到下行均线），
    1h 触发、止损、最差入场价与现行规则完全相同，只换日线背景。阈值全部是示例值，未经数据验证。
"""
from __future__ import annotations

import math
import os
import sys
from datetime import timedelta

import pandas as pd
from pandas import DataFrame
from freqtrade.strategy import informative

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from framework_base import FrameworkStrategy  # noqa: E402


# ---------------------------------------------------------------- 可选模式（全部是示例值，未经数据验证）
EXIT_DEFAULTS = {"mode": "V0"}
EXIT_MODES = ("V0", "V1", "V2", "V3")
TRIM_R, TRIM_FRAC = 3.0, 0.15          # +3R 卖出 15%（Luk 原话 +3R~+5R 卖 10–15%，取一个固定值）
FAST_LOOKBACK, FAST_MIN = 10, 8        # V3：最近 10 根日线中 ≥ 8 根收在 EMA9 同侧算"快速趋势"

ENTRY_DEFAULTS = {"mode": "proxy"}
ENTRY_MODES = ("proxy", "daily_pullback")
PB = {                                  # 日线回撤背景（多）；空单镜像
    "lookback": 20,                    # 回看天数
    "min_run_pct": 15.0,               # 回看期内最高收盘比 20 天前收盘至少高 15%（"先证明强势"）
    "min_days": 3, "max_days": 7,      # 距回看期最高收盘 3–7 天（Luk：回撤 3–7 天）
    "touch_tol": 0.005,                # 最低价 ≤ EMA9 × 1.005（回到 EMA9 附近）
    "hold_tol": 0.01,                  # 收盘 ≥ EMA21 × 0.99（没有有效跌破 EMA21）
    "slope_days": 5,                   # EMA21 比 5 天前高（上行）
    "s_min_days": 2, "s_max_days": 4,  # 空单：距最低收盘 2–4 天（Luk：弱反弹 2–4 天）
}


def _mode_settings(config: dict | None, key: str, defaults: dict, modes: tuple) -> dict:
    """合并并校验 luk_exit / luk_entry 配置。取值无效时报错：研究不能悄悄跑错方案。"""
    raw = (config or {}).get(key) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{key} 必须是 JSON 对象")
    unknown = set(raw) - set(defaults)
    if unknown:
        raise ValueError(f"{key} 含未知参数：{sorted(unknown)}")
    st = {**defaults, **raw}
    if st["mode"] not in modes:
        raise ValueError(f"{key}.mode 必须是 {list(modes)} 之一")
    return st


def exit_settings(config: dict | None) -> dict:
    return _mode_settings(config, "luk_exit", EXIT_DEFAULTS, EXIT_MODES)


def entry_settings(config: dict | None) -> dict:
    return _mode_settings(config, "luk_entry", ENTRY_DEFAULTS, ENTRY_MODES)


def daily_columns(df: DataFrame) -> DataFrame:
    """日线指标（只用当天及以前的已收盘日线，informative 合并时由 freqtrade 保证 D 日收盘后才可见）。"""
    d = df.copy()
    c = d["close"]
    d["sma50"] = c.rolling(50).mean()
    d["trend_ok"] = ((c > d["sma50"]) & (d["sma50"] > d["sma50"].shift(5))).astype(int)
    d["trend_short"] = ((c < d["sma50"]) & (d["sma50"] < d["sma50"].shift(5))).astype(int)
    d["ema9"] = c.ewm(span=9, adjust=False).mean()
    d["ema21"] = c.ewm(span=21, adjust=False).mean()
    d["ema50"] = c.ewm(span=50, adjust=False).mean()
    d["fast_up"] = ((c > d["ema9"]).astype(int).rolling(FAST_LOOKBACK).sum() >= FAST_MIN).astype(int)
    d["fast_down"] = ((c < d["ema9"]).astype(int).rolling(FAST_LOOKBACK).sum() >= FAST_MIN).astype(int)
    n = PB["lookback"]
    hi = c.rolling(n).max()
    lo = c.rolling(n).min()
    base = c.shift(n)
    days_hi = c.rolling(n).apply(lambda a: len(a) - 1 - a.argmax(), raw=True)
    days_lo = c.rolling(n).apply(lambda a: len(a) - 1 - a.argmin(), raw=True)
    e9, e21, e50 = d["ema9"], d["ema21"], d["ema50"]
    d["pb_long"] = ((hi >= base * (1 + PB["min_run_pct"] / 100))
                    & days_hi.between(PB["min_days"], PB["max_days"])
                    & (d["low"] <= e9 * (1 + PB["touch_tol"]))
                    & (c >= e21 * (1 - PB["hold_tol"]))
                    & (e21 > e21.shift(PB["slope_days"])) & (e21 > e50)).astype(int)
    d["pb_short"] = ((lo <= base * (1 - PB["min_run_pct"] / 100))
                     & days_lo.between(PB["s_min_days"], PB["s_max_days"])
                     & (d["high"] >= e9 * (1 - PB["touch_tol"]))
                     & (c <= e21 * (1 + PB["hold_tol"]))
                     & (e21 < e21.shift(PB["slope_days"])) & (e21 < e50)).astype(int)
    return d


class MartinLukPullback(FrameworkStrategy):
    timeframe = "1h"
    startup_candle_count = 240
    can_short = True
    # v2.24：默认风险配置（配置 fw_limits / fw_risk_scaling 填了值就覆盖这里）。来源：
    #   可接受最大回撤 15%（用户设定）÷ 测量回测最大回撤 36.95R（经数据验证，仅 OKX 五个币 2026-08-01 至 12-03、224 笔）
    #   → 单笔风险 0.406%；总在险风险 = 单笔 × 测量回测同时持仓峰值 5 = 2.03%。
    #   样本只有 4 个月：历史最大回撤是下限，未来可能更大；换交易对、换周期或补充更长历史后要重新推导（fwresearch limits）。
    framework_params = {"max_position_leverage": 50, "risk_per_trade": 0.00406, "max_open_risk": 0.0203}
    # 弹性风险：已实现回撤达到 15% 的 33% / 50% / 67%（约 5% / 7.5% / 10%）时，单笔与总在险风险按 0.75 / 0.5 / 0.25 倍执行；
    # 回撤收复后自动恢复。15% 是用户设定，分档比例与系数是示例值。
    risk_scaling = {"enabled": True, "max_dd_pct": 15}
    support_period = 20
    stop_period = 4
    target_r = 3.0
    pullback_tol = 0.005
    # v2.36：策略槽位与按行情改参数（fw_regime.slots / fw_regime.params，默认关闭）。用户设定（2026-12-11）：
    # 趋势槽位 = 本策略，上涨和下跌逻辑相同、只改参数；震荡槽位空置。范围是防止填错的硬边界，不是建议值。
    regime_slot = "trend"
    regime_params = {
        "support_period": {"base": 20, "type": int, "min": 5, "max": 100},      # 回踩均线周期（1h K 线根数）
        "stop_period": {"base": 4, "type": int, "min": 2, "max": 24},           # 止损回看根数
        "pullback_tol": {"base": 0.005, "type": float, "min": 0.0, "max": 0.03},  # 回踩容差：上一根收盘 ≤ 均线 ×（1 + 容差）
        "target_r": {"base": 3.0, "type": float, "min": 1.0, "max": 10.0},      # V0 全部平仓的 R 倍数；V1–V3 卖出 15% 的 R 倍数
        "exit_mode": {"base": "V0", "choices": list(EXIT_MODES)},              # 退出模式（与 luk_exit 二选一）
    }

    def _pair_enabled(self, pair: str | None) -> bool:
        """静态白名单（pair_whitelist 非空）时只做名单里的合约；全市场配置（VolumePairList 等，pair_whitelist 为空）时
        由 freqtrade 的动态白名单决定（v2.23：原版在全市场配置下不会产生任何信号）。"""
        if not pair:
            return False
        config = getattr(self, "config", None) or {}
        exchange = config.get("exchange") or {}
        whitelist = exchange.get("pair_whitelist") or []
        return pair in whitelist if whitelist else True

    @informative("1d")
    def populate_indicators_1d(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return daily_columns(dataframe)

    def validate_settings(self) -> None:
        """luk_exit 和 fw_regime.params 里的 exit_mode 不能同时设：避免两处设置互相覆盖。"""
        cfg = getattr(self, "config", None) or {}
        st = self.regime_settings()
        uses = st["params"]["enabled"] and any("exit_mode" in st["params"][k]["strategy"] for k in ("up", "down"))
        if uses and (cfg.get("luk_exit") or {}).get("mode", "V0") != "V0":
            raise ValueError("luk_exit 和 fw_regime.params 的 exit_mode 只能设一处")

    def _exit_mode(self, trade) -> str:
        """这笔交易的退出模式：luk_exit（全局）或按开仓时行情的 exit_mode（v2.36）。"""
        mode = exit_settings(getattr(self, "config", None))["mode"]
        return mode if mode != "V0" else self.trade_param(trade, "exit_mode")

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe.copy()
        for n in self.regime_param_values("support_period"):       # v2.36：各行情可能用到的周期都算（都只用过去的 K 线）
            df[f"support_{n}"] = df["close"].rolling(n).mean()
        for n in self.regime_param_values("stop_period"):
            df[f"stop_low_{n}"] = df["low"].rolling(n).min()
            df[f"stop_high_{n}"] = df["high"].rolling(n).max()
        df["support"] = df[f"support_{self.support_period}"] if f"support_{self.support_period}" in df \
            else df["close"].rolling(self.support_period).mean()
        df["stop_low"] = df["low"].rolling(self.stop_period).min()
        df["stop_high"] = df["high"].rolling(self.stop_period).max()
        return df

    def _pick(self, df: DataFrame, name: str, prefix: str) -> pd.Series:
        """按每一行的行情状态，从预先算好的 prefix_<值> 列里取对应的那一列（v2.36）。"""
        per = self.regime_param(df, name)
        out = pd.Series(float("nan"), index=df.index)
        for n in per.unique():
            m = per == n
            out[m] = df.loc[m, f"{prefix}_{n}"]
        return out

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe.copy()
        df["enter_short"] = 0
        df["enter_long"], df["enter_tag"] = 0, ""
        df["fw_stop"], df["fw_entry_cap"] = float("nan"), float("nan")
        if not self._pair_enabled(metadata.get("pair")) or "trend_ok_1d" not in df:
            return df
        daily = entry_settings(getattr(self, "config", None))["mode"] == "daily_pullback"
        long_bg, short_bg = ("pb_long_1d", "pb_short_1d") if daily else ("trend_ok_1d", "trend_short_1d")
        tag_l, tag_s = ("luk_dpb_long", "luk_dpb_short") if daily else ("luk_pullback_proxy_v1", "luk_short_proxy_v2")
        # v2.36：均线周期、止损回看根数、回踩容差按每一行的行情状态取值（params 关闭时 = 原值，与 v2.35 逐行相同）
        df["support"] = self._pick(df, "support_period", "support")
        df["stop_low"] = self._pick(df, "stop_period", "stop_low")
        df["stop_high"] = self._pick(df, "stop_period", "stop_high")
        tol = self.regime_param(df, "pullback_tol").astype(float)
        sup_prev = df["support_prev"] = self._pick_prev(df)
        pullback = ((df["low"].shift(1) <= sup_prev)
                    & (df["close"].shift(1) <= sup_prev * (1 + tol)))
        cond = (df[long_bg].eq(1) & pullback & (df["close"] > df["support"])
                & (df["close"] > df["high"].shift(1)) & (df["close"] > df["open"])
                & (df["volume"] > 0) & df["stop_low"].notna())
        df.loc[cond, ["enter_long", "enter_tag"]] = (1, tag_l)
        df.loc[cond, "fw_stop"] = df.loc[cond, "stop_low"] * 0.999
        df.loc[cond, "fw_entry_cap"] = df.loc[cond, "close"] * 1.001
        if short_bg in df:
            bounce = ((df["high"].shift(1) >= sup_prev)
                      & (df["close"].shift(1) >= sup_prev * (1 - tol)))
            short = (df[short_bg].eq(1) & bounce & (df["close"] < df["support"])
                     & (df["close"] < df["low"].shift(1)) & (df["close"] < df["open"])
                     & (df["volume"] > 0) & df["stop_high"].notna())
            df.loc[short, ["enter_short", "enter_tag"]] = (1, tag_s)
            df.loc[short, "fw_stop"] = df.loc[short, "stop_high"] * 1.001
            df.loc[short, "fw_entry_cap"] = df.loc[short, "close"] * 0.999
        # FrameworkStrategy.advise_entry applies plan encoding and direction checks.
        # populate_entry_trend must return raw Freqtrade signal columns.
        return df

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"], dataframe["exit_short"] = 0, 0
        return dataframe

    def _pick_prev(self, df: DataFrame) -> pd.Series:
        """上一根 K 线的支撑均线，周期按本行的状态取（本行判断“上一根回踩了哪条均线”，用同一条均线）。"""
        per = self.regime_param(df, "support_period")
        out = pd.Series(float("nan"), index=df.index)
        for n in per.unique():
            m = per == n
            out[m] = df[f"support_{n}"].shift(1)[m]
        return out

    def take_profit_legs(self, trade):
        if self._exit_mode(trade) == "V0":
            return []
        r = float(self.trade_param(trade, "target_r"))
        return [(r, TRIM_FRAC, "luk_trim_3R" if r == TRIM_R else f"luk_trim_{r:g}R")]

    def strategy_exit(self, pair, trade, current_time, current_rate, last_row):
        mode = self._exit_mode(trade)
        if mode != "V0":
            return self._trail_exit(mode, trade, current_time, current_rate, last_row)
        stop = trade.get_custom_data("stop_px")
        if stop is None or not math.isfinite(float(stop)):
            return None
        r = float(self.trade_param(trade, "target_r"))                 # v2.36：按开仓时的行情，持仓期间不变
        tag = "3R" if r == self.target_r else f"{r:g}R"
        if trade.is_short:
            if trade.open_rate >= float(stop):
                return None
            target = trade.open_rate - r * (float(stop) - trade.open_rate)
            return f"luk_{tag}_short" if current_rate <= target else None
        if trade.open_rate <= float(stop):
            return None
        target = trade.open_rate + r * (trade.open_rate - float(stop))
        return f"luk_{tag}_long" if current_rate >= target else None

    @staticmethod
    def _trimmed(trade) -> bool:
        """+3R 那一笔是否已经成交：按实际数量判断（与框架分批止盈同一口径，允许 2% 取整误差）。"""
        init = float(trade.get_custom_data("init_amount") or trade.amount)
        if init <= 0:
            return False
        return 1.0 - float(trade.amount) / init >= TRIM_FRAC * 0.98

    def _trail_exit(self, mode, trade, current_time, current_rate, last_row):
        short = bool(trade.is_short)
        side = "short" if short else "long"
        if trade.get_custom_data("luk_trail_ema") is None:        # V3：第一次检查时固定跟踪线，之后不再改变
            ema = {"V1": "ema9", "V2": "ema21"}.get(mode)
            if ema is None:
                fast = None if last_row is None else last_row.get("fast_down_1d" if short else "fast_up_1d")
                ema = "ema9" if fast is not None and not pd.isna(fast) and int(fast) == 1 else "ema21"
            trade.set_custom_data("luk_trail_ema", ema)
        if not self._trimmed(trade):
            return None                                           # 卖出前：只有原始止损（由框架负责）
        trim_at = trade.get_custom_data("luk_trim_at")
        if trim_at is None:
            trim_at = current_time.isoformat()
            trade.set_custom_data("luk_trim_at", trim_at)
        if (current_rate >= trade.open_rate) if short else (current_rate <= trade.open_rate):
            return f"luk_be_{side}"                               # 模拟保本
        if last_row is None:
            return None
        ema = trade.get_custom_data("luk_trail_ema")
        close_d, ema_d, date_d = last_row.get("close_1d"), last_row.get(f"{ema}_1d"), last_row.get("date_1d")
        if any(v is None or pd.isna(v) for v in (close_d, ema_d, date_d)):
            return None
        # 只认卖出之后才收盘的日线（日线 D 的收盘时刻 = D 的开盘日期 + 1 天）
        if pd.Timestamp(date_d) + timedelta(days=1) <= pd.Timestamp(trim_at):
            return None
        broken = float(close_d) > float(ema_d) if short else float(close_d) < float(ema_d)
        return f"luk_trail_{ema}_{side}" if broken else None
