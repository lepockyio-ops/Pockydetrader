"""策略路由（v2.40，框架能力，只在运行 FwRouter 策略时生效）。

用户设定（2026-12-11）：震荡一套策略、趋势一套策略；震荡策略还没准备好，第一版只在趋势槽位挂 MartinLukPullback，震荡槽位空置。

配置 "fw_router"：槽位名 → 子策略类名（null = 空置）。默认 {"trend": "MartinLukPullback", "range": null}。
- 子策略要声明自己的槽位（类属性 regime_slot），必须与挂的槽位同名；周期（timeframe）必须与路由相同（第一版不做跨周期）。
- 每根 K 线按行情状态（fw_regime.slots：状态 → 槽位）选一个子策略，只用它的信号；入场计划记子策略名（k=）。
- 离场、分批止盈交回开仓的那个子策略；止损、仓位、总在险风险、名额由框架统一计算（同一个机器人）。
- 状态未知：只挂了一个子策略时交给它（再由 fw_regime.unknown 决定开不开）；挂了多个时不开新仓。
- 只挂一个子策略时，信号与单独运行这个子策略逐行相同（入场计划多一个 k=）。
"""
from __future__ import annotations

import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {"trend": "MartinLukPullback", "range": None}
PREFIX = "fwr_"                       # 子策略指标列的前缀：fwr_<槽位>__<列名>


def settings(config: dict | None) -> dict:
    """合并并校验 fw_router。取值无效时报错。返回 {槽位: 类名或 None}，保持配置里的顺序（第一个挂了策略的槽位是主策略）。"""
    raw = (config or {}).get("fw_router")
    if raw is None:
        return dict(DEFAULTS)
    if not isinstance(raw, dict) or not raw:
        raise ValueError("fw_router 必须是非空的 JSON 对象：{槽位: 子策略类名或 null}")
    out = {}
    for slot, name in raw.items():
        if not isinstance(slot, str) or not slot.strip() or any(ch in slot for ch in "|=") or "__" in slot:
            raise ValueError(f"fw_router 的槽位名无效：{slot!r}")
        if name is not None and (not isinstance(name, str) or not name.isidentifier()):
            raise ValueError(f"fw_router.{slot} 必须是策略类名或 null（空置）")
        if name == "FwRouter":
            raise ValueError("fw_router 不能挂 FwRouter 自己")
        out[slot] = name
    if not any(out.values()):
        raise ValueError("fw_router 至少要在一个槽位挂子策略")
    return out


def mounted(st: dict) -> dict:
    """挂了子策略的槽位 → 类名。"""
    return {k: v for k, v in st.items() if v}


def load_class(name: str):
    """按类名加载子策略：user_data/strategies/<类名>.py 里的同名类，必须继承 FrameworkStrategy。"""
    from framework_base import FrameworkStrategy

    try:
        mod = importlib.import_module(name)
    except ImportError as e:
        raise ValueError(f"fw_router：找不到子策略 {name}（user_data/strategies/{name}.py）：{e}") from e
    cls = getattr(mod, name, None)
    if not isinstance(cls, type) or not issubclass(cls, FrameworkStrategy):
        raise ValueError(f"fw_router：{name}.py 里没有继承 FrameworkStrategy 的 {name} 类")
    if getattr(cls, "is_router", False):
        raise ValueError(f"fw_router：{name} 是路由策略，不能挂进路由")
    return cls


def col(slot: str, name: str) -> str:
    return f"{PREFIX}{slot}__{name}"


def split_col(c: str) -> tuple[str, str] | None:
    """fwr_<槽位>__<列名> → (槽位, 列名)；不是子策略列时 None。"""
    if not c.startswith(PREFIX) or "__" not in c[len(PREFIX):]:
        return None
    slot, _, name = c[len(PREFIX):].partition("__")
    return slot, name
