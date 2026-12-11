"""FwRouter：策略路由（v2.40）。一个机器人里按行情状态切换子策略，规则见 fw_router.py。

用法（回测）：--strategy FwRouter，叠加 examples/configs/router_trend_only.json（fw_regime.slots + fw_router）。
用户设定（2026-12-11）：第一版只在趋势槽位挂 MartinLukPullback，震荡槽位空置。**未经验证**：没有跑过研究判定。

- 风险参数（framework_params、risk_scaling）用主策略（fw_router 里第一个挂了策略的槽位）的值；配置 fw_limits / fw_risk_scaling 照常覆盖。
- 选股（fw_selection）由路由统一调用一次，按路由自己的配置（默认关闭），子策略自己的默认开关（例如 MartinLukML05）不生效。
- 子策略的退出信号（populate_exit_trend）只作用于它自己开的仓：在 strategy_exit 里按开仓时的子策略检查。
"""
from __future__ import annotations

import logging
import os
import sys

import pandas as pd
from pandas import DataFrame

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fw_router as R  # noqa: E402
import fw_regime as RG  # noqa: E402
from framework_base import FrameworkStrategy, decode_plan  # noqa: E402

logger = logging.getLogger(__name__)

SIGNAL_COLS = ("enter_long", "enter_short", "enter_tag", "fw_stop", "fw_entry_cap", "fw_entry_price", "fw_entry_mode",
               "fw_news_ev", "fw_priority")
EXIT_COLS = ("exit_long", "exit_short")


class FwRouter(FrameworkStrategy):
    is_router = True
    timeframe = "1h"
    startup_candle_count = 240
    can_short = True
    regime_slot = None

    def __init__(self, config: dict) -> None:
        super().__init__(config)
        subs = self.router_subs()                          # 配置无效时启动就报错
        self.startup_candle_count = max([type(self).startup_candle_count, *(s.startup_candle_count for s in subs.values())])

    # ---------------------------------------------------------- 子策略
    def router_settings(self) -> dict:
        return R.settings(getattr(self, "config", None))

    def router_subs(self) -> dict:
        """挂了子策略的槽位 → 子策略实例（与路由共用同一份配置和数据接口）。"""
        st = self.router_settings()
        key = tuple(st.items())
        if getattr(self, "_router_key", None) != key:
            subs = {}
            for slot, name in R.mounted(st).items():
                cls = R.load_class(name)
                if cls.regime_slot != slot:
                    raise ValueError(f"fw_router：{name} 声明的槽位是 {cls.regime_slot}，不能挂在 {slot}")
                subs[slot] = cls(self.config)
            self._router_subs, self._router_key = subs, key
        for s in self._router_subs.values():
            s.dp = getattr(self, "dp", None)
            s.wallets = getattr(self, "wallets", None)
        return self._router_subs

    def _primary(self):
        return next(iter(self.router_subs().values()))

    @property
    def framework_params(self) -> dict:
        return dict(self._primary().framework_params or {})

    @property
    def risk_scaling(self):
        return self._primary().risk_scaling

    @property
    def uses_news(self) -> bool:
        return any(s.uses_news for s in self.router_subs().values())

    @property
    def regime_params(self) -> dict:
        """各子策略声明的可按行情调的参数（合并；同名但声明不同时启动报错）。"""
        out: dict = {}
        for s in self.router_subs().values():
            for k, v in (s.regime_params or {}).items():
                if k in out and out[k] != v:
                    raise ValueError(f"fw_router：子策略对参数 {k} 的声明不一致，不能一起挂")
                out[k] = v
        return out

    def regime_slots(self) -> set:
        return set(self.router_subs())

    def strategy_files(self) -> list:
        import inspect

        files = super().strategy_files()
        for s in self.router_subs().values():
            try:
                files.append(inspect.getfile(type(s)))
            except (TypeError, OSError):
                pass
        return list(dict.fromkeys(files))

    def validate_settings(self) -> None:
        subs = self.router_subs()
        for slot, s in subs.items():
            if s.timeframe != self.timeframe:
                raise ValueError(f"fw_router：{type(s).__name__} 的周期是 {s.timeframe}，与路由的 {self.timeframe} 不同"
                                 "（第一版不做跨周期；用 --timeframe 或换子策略）")
        rg = self.regime_settings()
        if rg["slots"] is None and len(subs) > 1:
            raise ValueError("fw_router 挂了多个子策略时必须设定 fw_regime.slots（哪个状态用哪个槽位）")
        if rg["slots"] is not None:
            empty = sorted(set(subs) - set(rg["slots"].values()))
            if empty:
                logger.warning("策略路由：槽位 %s 挂了子策略，但 fw_regime.slots 没有状态用它（不会开仓）", empty)
        prim = self._primary()
        for s in subs.values():
            if s is not prim and (s.framework_params != prim.framework_params or s.risk_scaling != prim.risk_scaling):
                logger.warning("策略路由：%s 的风险参数与主策略 %s 不同，统一按主策略执行", type(s).__name__, type(prim).__name__)
            s.validate_settings()
        logger.info("策略路由：%s；主策略 %s", {k: type(v).__name__ for k, v in subs.items()}, type(prim).__name__)

    def informative_pairs(self):
        out = [tuple(p) for p in super().informative_pairs()]
        for s in self.router_subs().values():
            try:
                out += [tuple(p) for p in s.gather_informative_pairs()]
            except Exception:                                  # noqa: BLE001
                logger.exception("策略路由：取 %s 的辅助数据列表出错", type(s).__name__)
        return list(dict.fromkeys(out))

    # ---------------------------------------------------------- 按行选子策略
    def route_rows(self, df: DataFrame) -> pd.Series:
        """每一行用哪个槽位（没有可用子策略时 None）。"""
        subs, st = self.router_subs(), self.regime_settings()
        only = next(iter(subs)) if len(subs) == 1 else None
        if st["slots"] is None:
            return pd.Series(only, index=df.index, dtype=object)
        state = df["regime"] if "regime" in df else pd.Series(float("nan"), index=df.index)

        def pick(v):
            name = RG.state_name(v)
            if name is None:
                return only                                 # 状态未知：只有一个子策略时交给它，再由 fw_regime.unknown 决定
            slot = st["slots"][name]
            return slot if slot in subs else None
        return pd.Series([pick(v) for v in state], index=df.index, dtype=object)

    def sub_frame(self, df: DataFrame, slot: str) -> DataFrame:
        """路由的数据框 → 某个子策略看到的数据框（公共列 + 它自己的指标列，去掉前缀）。"""
        base = [c for c in df.columns if R.split_col(c) is None]
        mine = {c: R.split_col(c)[1] for c in df.columns if (R.split_col(c) or (None,))[0] == slot}
        return pd.concat([df[base], df[list(mine)].rename(columns=mine)], axis=1)

    def sub_row(self, row, slot: str):
        if row is None:
            return None
        base = {c: row[c] for c in row.index if R.split_col(c) is None}
        base.update({R.split_col(c)[1]: row[c] for c in row.index if (R.split_col(c) or (None,))[0] == slot})
        return pd.Series(base)

    # ---------------------------------------------------------- freqtrade 接口
    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        extra = {}
        for slot, s in self.router_subs().items():
            sdf = s.advise_indicators(dataframe.copy(), metadata)
            for c in sdf.columns:
                if c not in dataframe.columns:
                    extra[R.col(slot, c)] = sdf[c].to_numpy()
        return pd.concat([dataframe, DataFrame(extra, index=dataframe.index)], axis=1) if extra else dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe.copy()
        df["enter_long"], df["enter_short"], df["enter_tag"] = 0, 0, ""
        df["fw_stop"], df["fw_entry_cap"] = float("nan"), float("nan")
        df["fw_route"] = pd.Series(None, index=df.index, dtype=object)
        route = self.route_rows(df)
        for slot, s in self.router_subs().items():
            rows = route == slot
            if not rows.any():
                continue
            sig = s.populate_entry_trend(self.sub_frame(dataframe, slot), metadata)
            for c in SIGNAL_COLS:
                if c in sig:
                    if c not in df:
                        df[c] = pd.Series(None if sig[c].dtype == object else float("nan"), index=df.index, dtype=sig[c].dtype)
                    df.loc[rows, c] = sig.loc[rows, c]
            hit = rows & ((sig.get("enter_long", 0) == 1) | (sig.get("enter_short", 0) == 1))
            df.loc[hit, "fw_route"] = type(s).__name__
        return df

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe.copy()
        df["exit_long"], df["exit_short"] = 0, 0                 # 全局退出信号不用：按开仓的子策略在 strategy_exit 里查
        for slot, s in self.router_subs().items():
            sig = s.populate_exit_trend(self.sub_frame(dataframe, slot), metadata)
            for c in EXIT_COLS:
                df[R.col(slot, c)] = sig[c].fillna(0).astype(int).to_numpy() if c in sig else 0
        return df

    # ---------------------------------------------------------- 离场交回开仓的子策略
    def trade_slot(self, trade) -> str | None:
        subs = self.router_subs()
        plan = decode_plan(getattr(trade, "enter_tag", None))
        name = plan.get("route") if plan else None
        for slot, s in subs.items():
            if type(s).__name__ == name:
                return slot
        if len(subs) == 1:
            return next(iter(subs))                          # v2.40 以前开的仓或没记录：只有一个子策略时交给它
        self._regime_warn(f"route:{getattr(trade, 'id', None)}", "策略路由：%s 的开仓子策略 %s 没有挂载，只由框架管理止损",
                          getattr(trade, "pair", None), name)
        return None

    def take_profit_legs(self, trade):
        slot = self.trade_slot(trade)
        return self.router_subs()[slot].take_profit_legs(trade) if slot else []

    def strategy_exit(self, pair, trade, current_time, current_rate, last_row):
        slot = self.trade_slot(trade)
        if slot is None:
            return None
        s = self.router_subs()[slot]
        row = self.sub_row(last_row, slot)
        out = s.strategy_exit(pair, trade, current_time, current_rate, row)
        if out:
            return out
        side = "exit_short" if trade.is_short else "exit_long"
        if row is not None and row.get(side) == 1:
            return f"{type(s).__name__}_exit_signal"
        return None
