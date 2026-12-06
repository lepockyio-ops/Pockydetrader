"""框架依赖的 freqtrade 内部行为（升级 freqtrade 时先跑这一组）。版本固定在 pyproject.toml；这些断言失败说明新版改了框架依赖的地方。"""
from __future__ import annotations

import inspect
import re
from pathlib import Path

import freqtrade
from freqtrade.freqtradebot import FreqtradeBot
from freqtrade.strategy.interface import IStrategy

ROOT = Path(__file__).resolve().parents[1]


def test_installed_version_matches_pin():
    pin = re.search(r'freqtrade==([\d.]+)', (ROOT / "pyproject.toml").read_text("utf-8")).group(1)
    assert freqtrade.__version__ == pin


def test_reanalysis_memo_exists():
    """新闻事件立即重新评估：清掉 IStrategy 记住的“最后分析过的 K 线”（私有属性，名字改了会退化为等下一根 K 线）。"""
    src = inspect.getsource(IStrategy._analyze_ticker_internal)
    assert "__last_candle_seen_per_pair" in src and "process_only_new_candles" in src


def test_bot_loop_start_runs_before_analyze():
    src = inspect.getsource(FreqtradeBot.process)
    assert src.index("bot_loop_start") < src.index("strategy.analyze(")


def test_live_price_clamp_still_exists():
    """审计 H2：实盘把自定义价格夹到对手价 ± custom_price_max_distance_ratio（框架另做计划边界核对）。"""
    src = inspect.getsource(FreqtradeBot.get_valid_price)
    assert "custom_price_max_distance_ratio" in src


def test_exchange_stop_skips_local_stop_check_in_live():
    """审计 H3：开着交易所端止损时实盘不做本地止损检查（框架另查交易所上是否真的挂着止损单）。"""
    src = inspect.getsource(IStrategy.ft_stoploss_reached)
    assert "stoploss_on_exchange" in src
