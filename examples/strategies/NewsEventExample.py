"""示例策略：新闻事件做空（v2.22；仅用于验证框架的新闻接口能跑通，不代表有正期望，不要直接用于交易）。

规则（全部是示例值，未经数据验证）：
- 某个币出现利空事件（被盗 security、脱锚 depeg、下架 delisting），且归属方式是 rule（币种是主语），
  或是 tag（EQN 币种标签）并且类别是 security / delisting：做空；
- 止损：信号 K 线收盘价上方 2%；最差入场价：收盘价下方 0.9%（价格已经跌太多就不追，框架按 H2 规则拒绝）；
- 直接成交（taker）：新闻单要快；
- 止盈：2R 平掉一半；持仓 24 小时后离场（news_time_exit）。
做多方向的利好（listing）这里不用；你可以照同样的写法加。

实盘（dry_run = false 且不是官方模拟盘）默认不真实下新闻单，只写影子账本（fw_news.live_orders = false）。
回测需要新闻事件历史：
  python -m fwresearch news history --archive research/news --out research/news_events_history.json
  S03_NEWS_EVENTS_HISTORY=research/news_events_history.json freqtrade backtesting -c $S03_FT_CONFIG \\
      --strategy NewsEventExample --strategy-path examples/strategies --timeframe-detail 1m
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta

import pandas as pd
from pandas import DataFrame

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "user_data", "strategies"))
from framework_base import FrameworkStrategy  # noqa: E402


class NewsEventExample(FrameworkStrategy):
    timeframe = "5m"
    startup_candle_count = 30
    uses_news = True                                # 框架加 news_bias / news_category / news_event_id … 列
    # 新闻单只用直接成交：delay1（推迟一根 K 线）对“几秒内成交”的新闻单是更差的假设，这里保留默认压力方案
    research_stress_waivers = {"fillthru": "只用直接成交（fw_entry_mode = taker），没有挂单"}

    SHORT_CATS = ("security", "depeg", "delisting")
    TAG_CATS = ("security", "delisting")
    STOP_PCT = 0.02
    CAP_PCT = 0.009
    HOLD = timedelta(hours=24)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        bearish = (df["news_bias"] == -1) & df["news_category"].isin(self.SHORT_CATS)
        trusted = (df["news_attribution"] == "rule") | df["news_category"].isin(self.TAG_CATS)
        short = bearish & trusted & (df["news_venue_risk"] == 0) & (df["volume"] > 0)
        df.loc[short, "enter_short"] = 1
        df.loc[short, "enter_tag"] = "news_" + df.loc[short, "news_category"].astype(str)
        df.loc[short, "fw_stop"] = df.loc[short, "close"] * (1 + self.STOP_PCT)
        df.loc[short, "fw_entry_cap"] = df.loc[short, "close"] * (1 - self.CAP_PCT)
        df.loc[short, "fw_entry_mode"] = "taker"
        df.loc[short, "fw_news_ev"] = df.loc[short, "news_event_id"]   # 写进入场计划：去重、影子账本、复盘
        return df

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return dataframe

    def take_profit_legs(self, trade):
        return [(2.0, 0.5, "tp_2R")]

    def strategy_exit(self, pair: str, trade, current_time: datetime, current_rate: float,
                      last_row: pd.Series | None) -> str | None:
        opened = trade.open_date_utc
        return "news_time_exit" if current_time - opened >= self.HOLD else None
