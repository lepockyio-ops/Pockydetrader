"""MartinLukPullback：趋势回踩代理策略（v2.23 起为默认系统策略）。

来源：你的策略交接文档与 Binance Demo dry-run 使用的版本（信号代码不变；44 笔 dry-run 交易可以用这份代码逐笔复现）。
**未经验证**：是对 Martin Luk 公开交易思路的近似，不是他本人的系统；没有通过本框架的研究判定，不代表有正期望。
外部审查（2026-12）发现的问题见 docs/REFERENCE.md 的“MartinLukPullback 审查结论”。

规则（全部是策略原有的值，未经数据验证）：
- 做多：日线收盘 > 50 日 SMA 且 SMA 比 5 天前高；上一根 1 小时 K 线回踩 20 小时均线（最低价 ≤ 均线、收盘 ≤ 均线 × 1.005），
  本根收盘重新站上均线、高于上一根最高价、收阳；止损 = 最近 4 根最低价 × 0.999；最差入场价 = 收盘 × 1.001。
- 做空：上面的镜像（日线下跌趋势、反弹到均线后跌回）。
- 离场：3R 目标（luk_3R_long / luk_3R_short）；其余由框架负责（止损、分批止盈不设、交易所端止损等）。
- 方向过滤（v2.33，默认关闭，配置 "luk_regime" 打开）：BTC 日线收盘在 200 日均线上方只允许做多、下方只允许做空。
  动机：2026-06-01 至 12-01 Hyperliquid 测量回测里空头 +384R、多头 −70R，7–9 月震荡期是最大回撤来源（尚未验证过滤是否改善）。
  200 日、中性带宽都是示例值，未经数据验证；打开后是一次新的研究尝试，要登记。
"""
from __future__ import annotations

import math
import os
import sys

import logging

import pandas as pd
from pandas import DataFrame
from freqtrade.strategy import informative, merge_informative_pair

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from framework_base import FrameworkStrategy  # noqa: E402

logger = logging.getLogger(__name__)

# 方向过滤（市场状态）默认设置。配置里的 "luk_regime" 覆盖这里，例如回测时叠加一份
# {"luk_regime": {"enabled": true}} 的配置文件，就能和不叠加的结果对比。数值都是示例值，未经数据验证。
REGIME_DEFAULTS = {
    "enabled": False,       # 默认关闭：不改变现有实盘 / dry-run 行为
    "sma_days": 200,        # BTC 日线均线天数
    "band_pct": 0.0,        # 中性带：|收盘 / 均线 − 1| ≤ band_pct% 时多空都不开（0 = 不设中性带）
    "classes": None,        # 只对这些资产类别生效（例如 ["crypto"]；加密货币写 "crypto"）；None = 全部交易对
}


def regime_settings(config: dict | None) -> dict:
    """合并并校验 luk_regime 配置。取值无效时报错：研究不能悄悄跑错方案。"""
    raw = (config or {}).get("luk_regime") or {}
    if not isinstance(raw, dict):
        raise ValueError("luk_regime 必须是 JSON 对象")
    unknown = set(raw) - set(REGIME_DEFAULTS)
    if unknown:
        raise ValueError(f"luk_regime 含未知参数：{sorted(unknown)}")
    st = {**REGIME_DEFAULTS, **raw}
    if not isinstance(st["enabled"], bool):
        raise ValueError("luk_regime.enabled 必须是 true / false")
    n = st["sma_days"]
    if isinstance(n, bool) or not isinstance(n, int) or n < 2:
        raise ValueError("luk_regime.sma_days 必须是 ≥ 2 的整数")
    b = st["band_pct"]
    if isinstance(b, bool) or not isinstance(b, (int, float)) or not 0 <= b < 50:
        raise ValueError("luk_regime.band_pct 必须是 0–50 之间的百分数")
    c = st["classes"]
    if c is not None and (not isinstance(c, list) or not all(isinstance(x, str) for x in c)):
        raise ValueError("luk_regime.classes 必须是类别名列表或 null")
    return st


def regime_columns(btc_daily: DataFrame, sma_days: int, band_pct: float) -> DataFrame:
    """BTC 日线 → 每天收盘后的方向许可：regime_long / regime_short（1 允许，0 不允许）。
    均线数据不足（前 sma_days − 1 天）时为 NaN：调用方按“不知道市场状态就不开仓”处理。"""
    d = btc_daily[["date", "open", "high", "low", "close", "volume"]].copy()
    sma = d["close"].rolling(sma_days, min_periods=sma_days).mean()
    k = band_pct / 100.0
    known = sma.notna()
    d["regime_long"] = (d["close"] > sma * (1 + k)).astype(float).where(known)
    d["regime_short"] = (d["close"] < sma * (1 - k)).astype(float).where(known)
    return d[["date", "open", "high", "low", "close", "volume", "regime_long", "regime_short"]]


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
        df = dataframe.copy()
        df["sma50"] = df["close"].rolling(50).mean()
        df["trend_ok"] = ((df["close"] > df["sma50"])
                          & (df["sma50"] > df["sma50"].shift(5))).astype(int)
        df["trend_short"] = ((df["close"] < df["sma50"]) & (df["sma50"] < df["sma50"].shift(5))).astype(int)
        return df

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe.copy()
        df["support"] = df["close"].rolling(self.support_period).mean()
        df["stop_low"] = df["low"].rolling(self.stop_period).min()
        df["stop_high"] = df["high"].rolling(self.stop_period).max()
        return df

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe.copy()
        df["enter_short"] = 0
        df["enter_long"], df["enter_tag"] = 0, ""
        df["fw_stop"], df["fw_entry_cap"] = float("nan"), float("nan")
        if not self._pair_enabled(metadata.get("pair")) or "trend_ok_1d" not in df:
            return df
        pullback = ((df["low"].shift(1) <= df["support"].shift(1))
                    & (df["close"].shift(1) <= df["support"].shift(1) * 1.005))
        cond = (df["trend_ok_1d"].eq(1) & pullback & (df["close"] > df["support"])
                & (df["close"] > df["high"].shift(1)) & (df["close"] > df["open"])
                & (df["volume"] > 0) & df["stop_low"].notna())
        df.loc[cond, ["enter_long", "enter_tag"]] = (1, "luk_pullback_proxy_v1")
        df.loc[cond, "fw_stop"] = df.loc[cond, "stop_low"] * 0.999
        df.loc[cond, "fw_entry_cap"] = df.loc[cond, "close"] * 1.001
        if "trend_short_1d" in df:
            bounce = ((df["high"].shift(1) >= df["support"].shift(1))
                      & (df["close"].shift(1) >= df["support"].shift(1) * 0.995))
            short = (df["trend_short_1d"].eq(1) & bounce & (df["close"] < df["support"])
                     & (df["close"] < df["low"].shift(1)) & (df["close"] < df["open"])
                     & (df["volume"] > 0) & df["stop_high"].notna())
            df.loc[short, ["enter_short", "enter_tag"]] = (1, "luk_short_proxy_v2")
            df.loc[short, "fw_stop"] = df.loc[short, "stop_high"] * 1.001
            df.loc[short, "fw_entry_cap"] = df.loc[short, "close"] * 0.999
        df = self._apply_regime(df, metadata.get("pair"))
        # FrameworkStrategy.advise_entry applies plan encoding and direction checks.
        # populate_entry_trend must return raw Freqtrade signal columns.
        return df

    def regime_settings(self) -> dict:
        return regime_settings(getattr(self, "config", None))

    def _regime_frame(self, df: DataFrame, pair: str) -> DataFrame | None:
        """把 BTC 日线的方向许可对齐到本交易对的 1 小时 K 线（merge_informative_pair：当天日线收盘后才可用，无前视）。
        BTC 日线由框架的 informative_pairs() 订阅；取不到时返回 None。"""
        st = self.regime_settings()
        btc = self._btc_pair(pair)
        try:
            daily = self.dp.get_pair_dataframe(btc, "1d")
        except Exception:                                   # noqa: BLE001
            daily = None
        if daily is None or daily.empty:
            return None
        reg = regime_columns(daily, st["sma_days"], st["band_pct"])
        merged = merge_informative_pair(df[["date"]].copy(), reg, self.timeframe, "1d", ffill=True)
        return merged

    def _apply_regime(self, df: DataFrame, pair: str | None) -> DataFrame:
        """方向过滤（默认关闭）：BTC 在均线上方只留做多信号，下方只留做空信号；状态未知时两边都去掉。"""
        st = self.regime_settings()
        df["regime_long"], df["regime_short"] = 1, 1
        if not st["enabled"] or not pair:
            return df
        if st["classes"] is not None:
            cls = self.asset_class(pair) or "crypto"
            if cls not in st["classes"]:
                return df
        m = self._regime_frame(df, pair)
        if m is None:
            logger.warning("方向过滤：取不到 %s 的日线，%s 本轮不开仓", self._btc_pair(pair), pair)
            df["regime_long"], df["regime_short"] = 0, 0
        else:
            df["regime_long"] = pd.to_numeric(m["regime_long_1d"], errors="coerce").fillna(0).astype(int).to_numpy()
            df["regime_short"] = pd.to_numeric(m["regime_short_1d"], errors="coerce").fillna(0).astype(int).to_numpy()
            unknown = int(m["regime_long_1d"].isna().sum())
            if unknown:
                logger.warning("方向过滤：%s 有 %d / %d 根 K 线算不出 BTC %d 日均线（日线历史不够），这些 K 线不开仓",
                               pair, unknown, len(m), st["sma_days"])
        drop_long = df["enter_long"].eq(1) & df["regime_long"].eq(0)
        drop_short = df["enter_short"].eq(1) & df["regime_short"].eq(0)
        df.loc[drop_long, "enter_long"] = 0
        df.loc[drop_short, "enter_short"] = 0
        gone = (drop_long | drop_short) & df["enter_long"].eq(0) & df["enter_short"].eq(0)
        df.loc[gone, "enter_tag"] = ""
        df.loc[gone, ["fw_stop", "fw_entry_cap"]] = float("nan")
        return df

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"], dataframe["exit_short"] = 0, 0
        return dataframe

    def strategy_exit(self, pair, trade, current_time, current_rate, last_row):
        stop = trade.get_custom_data("stop_px")
        if stop is None or not math.isfinite(float(stop)):
            return None
        if trade.is_short:
            if trade.open_rate >= float(stop):
                return None
            target = trade.open_rate - self.target_r * (float(stop) - trade.open_rate)
            return "luk_3R_short" if current_rate <= target else None
        if trade.open_rate <= float(stop):
            return None
        target = trade.open_rate + self.target_r * (trade.open_rate - float(stop))
        return "luk_3R_long" if current_rate >= target else None
