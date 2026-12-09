"""MartinLukPullback：趋势回踩代理策略（v2.23 起为默认系统策略）。

来源：你的策略交接文档与 Binance Demo dry-run 使用的版本（信号代码不变；44 笔 dry-run 交易可以用这份代码逐笔复现）。
**未经验证**：是对 Martin Luk 公开交易思路的近似，不是他本人的系统；没有通过本框架的研究判定，不代表有正期望。
外部审查（2026-12）发现的问题见 docs/REFERENCE.md 的“MartinLukPullback 审查结论”。

规则（全部是策略原有的值，未经数据验证）：
- 做多：日线收盘 > 50 日 SMA 且 SMA 比 5 天前高；上一根 1 小时 K 线回踩 20 小时均线（最低价 ≤ 均线、收盘 ≤ 均线 × 1.005），
  本根收盘重新站上均线、高于上一根最高价、收阳；止损 = 最近 4 根最低价 × 0.999；最差入场价 = 收盘 × 1.001。
- 做空：上面的镜像（日线下跌趋势、反弹到均线后跌回）。
- 离场：3R 目标（luk_3R_long / luk_3R_short）；其余由框架负责（止损、分批止盈不设、交易所端止损等）。
- 选股 / 选币过滤（v2.35，默认关闭，配置 "luk_selection" 打开）：见 luk_selection.py。股票合约和加密货币用同一套规则，
  排名只在同一资产类别内部比较。规则来自 ML05（Martin Luk 访谈字幕），阈值都是示例值，未经数据验证；打开后是一次新的研究尝试，要登记。
"""
from __future__ import annotations

import math
import os
import sys

from pandas import DataFrame
from freqtrade.strategy import informative

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from framework_base import FrameworkStrategy  # noqa: E402
from luk_selection import SelectionMixin  # noqa: E402


class MartinLukPullback(SelectionMixin, FrameworkStrategy):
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
        df = self._apply_selection(df, metadata.get("pair"))
        # FrameworkStrategy.advise_entry applies plan encoding and direction checks.
        # populate_entry_trend must return raw Freqtrade signal columns.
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
