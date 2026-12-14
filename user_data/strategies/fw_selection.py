"""框架层的选币选股（v2.39，默认关闭，配置 "fw_selection" 打开；原 luk-ml05-strategy 分支的 luk_selection，v2.35 草稿）。
所有策略都经过它：FrameworkStrategy.advise_entry 在策略生成信号之后、方向检查和入场计划之前调用 _apply_selection。

来源：知识库 ML05（Martin Luk 访谈与直播字幕）。股票和加密货币用同一套规则，排名只在同一资产类别内部比较
（加密货币和加密货币比，美股合约和美股合约比）。

规则（Martin 原话的机械化近似；所有阈值都是示例值，未经数据验证）：
- liquidity：过去 20 根已收盘日线的日成交额中位数，在同类别里排前 top_pct%（他：日成交额 > 5 亿美元为第一层、1–5 亿为第二层；
  可选 min_quote_volume 绝对下限）。
- trend：单币趋势分桶为 leading 才能做多、lagging 才能做空（他的 Leading / Lagging 名单）；其余不交易。
  分桶用 fw_regime 的统一定义（v2.39：fw_regime.asset，默认 收盘 > EMA50 > EMA150），这里不再单独设参数。
- potent：过去 lookback_days 天里出现过一次“强势日”才允许做多：当日涨幅在同类别前 top_pct%、成交额 ≥ 前 20 日均值 × vol_mult、
  收盘在 EMA50 上方（他的 Potent 扫描：入名单后等 2–3 周回撤再买）。做空是镜像（大跌日、收盘在 EMA50 下方）。
- extension：入场时价格离上一根已收盘日线的 EMA9 不超过 max_ext_adr × ADR（他：不追延伸，回撤至少要回到日线 9 EMA 附近）。
- stop_cap：止损距离 ≤ min(adr_frac × ADR, max_stop_pct)（他：止损不超过 ADR 的一半，实际很少超过 3%）。
- breadth：同类别里 Leading 占比 ≥ long_min 才做多，Lagging 占比 ≥ short_min 才做空（他：看三个名单里各有多少只）。
- priority：写 fw_priority = 流动性排名分 + 30 日相对强度排名分（他：同主题里优先成交额最高、相对强度最强的）。
  框架在同一时刻信号多于名额时按它分配。

没有实现（见 ML05 第 7 节）：自身交易反馈降档（会改弹性风险，属于用户设定）、板块主题（缺板块分类数据）、
美股合约改用标的股票成交额（缺美股日线数据源）。

防前视：日线指标只用滚动窗口；横截面排名按日期逐日计算；再用 merge_asof 对齐到 1 小时 K 线（时点与 freqtrade merge_informative_pair 相同），
D 日的值在 D 日日线收盘后才可用。数据不足（例如 EMA150 需要约 150 根日线）时该条规则判为不通过：不知道就不开仓。
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd
from pandas import DataFrame

import fw_regime as RG                                 # v2.39：单币趋势分桶用统一定义

logger = logging.getLogger(__name__)

RULES = ("liquidity", "trend", "potent", "extension", "stop_cap", "breadth", "priority")

# 全部是示例值，未经数据验证。打开后每换一组值都是一次新的研究尝试，要登记。
SELECTION_DEFAULTS = {
    "enabled": False,
    "classes": None,               # 只对这些资产类别生效，例如 ["crypto"]；None = 全部（加密货币写 "crypto"）
    "rules": list(RULES),          # 打开哪些规则
    "min_universe": 5,             # 同类别交易对少于这个数时，横截面规则（liquidity / potent / breadth / priority）不可靠，判为不通过
    "liquidity": {"days": 20, "top_pct": 50.0, "min_quote_volume": None},
    "potent": {"lookback_days": 15, "top_pct": 10.0, "vol_mult": 1.5},
    "extension": {"ema": 9, "max_ext_adr": 0.5},
    "stop_cap": {"adr_days": 20, "adr_frac": 0.5, "max_stop_pct": 3.0},
    "breadth": {"long_min": 0.3, "short_min": 0.3},
    "priority": {"rs_days": 30},
}

_NUM = (int, float)


def _num(v, name, lo=None, hi=None, allow_none=False):
    if v is None and allow_none:
        return
    if isinstance(v, bool) or not isinstance(v, _NUM) or v != v:
        raise ValueError(f"fw_selection.{name} 必须是数字")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise ValueError(f"fw_selection.{name} 必须在 {lo}–{hi} 之间")


def selection_settings(config: dict | None) -> dict:
    """合并并校验 fw_selection 配置。取值无效时报错：研究不能悄悄跑错方案。
    返回值里的 trend（fast / slow）取自 fw_regime.asset：单币趋势只有一套定义。"""
    raw = (config or {}).get("fw_selection") or {}
    if "luk_selection" in (config or {}):
        raise ValueError("luk_selection 已改名为 fw_selection（v2.39）")
    if isinstance(raw, dict) and "trend" in raw:
        raise ValueError("fw_selection.trend 已取消（v2.39）：单币趋势分桶的均线在 fw_regime.asset 里设")
    if not isinstance(raw, dict):
        raise ValueError("fw_selection 必须是 JSON 对象")
    unknown = set(raw) - set(SELECTION_DEFAULTS)
    if unknown:
        raise ValueError(f"fw_selection 含未知参数：{sorted(unknown)}")
    st = {}
    for k, dv in SELECTION_DEFAULTS.items():
        v = raw.get(k, dv)
        if isinstance(dv, dict):
            if not isinstance(v, dict):
                raise ValueError(f"fw_selection.{k} 必须是 JSON 对象")
            bad = set(v) - set(dv)
            if bad:
                raise ValueError(f"fw_selection.{k} 含未知参数：{sorted(bad)}")
            v = {**dv, **v}
        st[k] = v
    if not isinstance(st["enabled"], bool):
        raise ValueError("fw_selection.enabled 必须是 true / false")
    c = st["classes"]
    if c is not None and (not isinstance(c, list) or not all(isinstance(x, str) for x in c)):
        raise ValueError("fw_selection.classes 必须是类别名列表或 null")
    r = st["rules"]
    if not isinstance(r, list) or any(x not in RULES for x in r):
        raise ValueError(f"fw_selection.rules 只能包含 {list(RULES)}")
    _num(st["min_universe"], "min_universe", 1)
    _num(st["liquidity"]["days"], "liquidity.days", 2, 400)
    _num(st["liquidity"]["top_pct"], "liquidity.top_pct", 0.1, 100)
    _num(st["liquidity"]["min_quote_volume"], "liquidity.min_quote_volume", 0, allow_none=True)
    _num(st["potent"]["lookback_days"], "potent.lookback_days", 1, 120)
    _num(st["potent"]["top_pct"], "potent.top_pct", 0.1, 100)
    _num(st["potent"]["vol_mult"], "potent.vol_mult", 0, 50)
    _num(st["extension"]["ema"], "extension.ema", 2, 100)
    _num(st["extension"]["max_ext_adr"], "extension.max_ext_adr", 0, 20)
    _num(st["stop_cap"]["adr_days"], "stop_cap.adr_days", 2, 200)
    _num(st["stop_cap"]["adr_frac"], "stop_cap.adr_frac", 0, 10)
    _num(st["stop_cap"]["max_stop_pct"], "stop_cap.max_stop_pct", 0.01, 50)
    _num(st["breadth"]["long_min"], "breadth.long_min", 0, 1)
    _num(st["breadth"]["short_min"], "breadth.short_min", 0, 1)
    _num(st["priority"]["rs_days"], "priority.rs_days", 2, 400)
    st["trend"] = dict(RG.settings(config)["asset"])
    return st


def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=int(n), adjust=False, min_periods=int(n)).mean()


def daily_features(d: DataFrame, st: dict, contract_size: float = 1.0, quote_volume: bool = False) -> DataFrame:
    """单个交易对的日线特征（只用当天及以前的数据）。quote_volume=True 表示 volume 已经是计价币成交额。"""

    d = d[["date", "open", "high", "low", "close", "volume"]].copy().reset_index(drop=True)
    c = d["close"].astype(float)
    qv = d["volume"].astype(float) if quote_volume else \
        d["volume"].astype(float) * (d["high"] + d["low"] + c).astype(float) / 3 * float(contract_size)
    ln = int(st["liquidity"]["days"])
    out = pd.DataFrame({"date": d["date"]})
    out["med_qv"] = qv.rolling(ln, min_periods=ln).median()
    fast = _ema(c, st["trend"]["fast"])
    out["bucket"] = RG.asset_bucket(c, st["trend"]["fast"], st["trend"]["slow"])     # v2.39：与 regime_asset 同一个定义
    out["above_fast"] = (c > fast).astype(float).where(fast.notna())
    out["ret1"] = c.pct_change()
    out["volx"] = qv / qv.rolling(20, min_periods=20).mean().shift(1)
    out["rs"] = c.pct_change(int(st["priority"]["rs_days"]))
    na = int(st["stop_cap"]["adr_days"])
    out["adr"] = (d["high"].astype(float) / d["low"].astype(float) - 1).rolling(na, min_periods=na).mean()
    out["ema_ext"] = _ema(c, st["extension"]["ema"])
    return out


def cross_section(feats: dict[str, DataFrame], st: dict, eligible: dict | None = None) -> dict[str, DataFrame]:
    """同类别全部交易对的日线特征 → 每个交易对每天的选股结果（列名以 sel_ 开头）。排名逐日计算，不跨日期。
    eligible（v2.51，幸存者偏差）：{交易对: 以日期为索引的布尔序列}；当天不满足当时条件的交易对不参与排名和计数，
    它自己当天的结果也是缺失（row_masks 判为不允许）。特征仍按完整日线计算。"""
    if not feats:
        return {}
    wide = {k: pd.DataFrame({p: f.set_index("date")[k] for p, f in feats.items()})
            for k in ("med_qv", "bucket", "above_fast", "ret1", "volx", "rs")}
    if eligible:
        mask = RG._eligible_wide(eligible, wide["bucket"])
        wide = {k: v.where(mask) for k, v in wide.items()}
    n = wide["bucket"].notna().sum(axis=1)                               # 当天能分类的交易对数
    liq_pct = wide["med_qv"].rank(axis=1, ascending=False, pct=True)      # 1/n = 成交额最高
    up_pct = wide["ret1"].rank(axis=1, ascending=False, pct=True)         # 当日涨幅排名
    dn_pct = wide["ret1"].rank(axis=1, ascending=True, pct=True)          # 当日跌幅排名
    rs_pct = wide["rs"].rank(axis=1, ascending=False, pct=True)
    p = st["potent"]
    tp, vm, lb = float(p["top_pct"]) / 100, float(p["vol_mult"]), int(p["lookback_days"])
    volok = wide["volx"] >= vm
    ev_long = ((up_pct <= tp) & (wide["ret1"] > 0) & volok & (wide["above_fast"] == 1)).astype(float)
    ev_short = ((dn_pct <= tp) & (wide["ret1"] < 0) & volok & (wide["above_fast"] == 0)).astype(float)
    pot_long = ev_long.rolling(lb, min_periods=1).max()
    pot_short = ev_short.rolling(lb, min_periods=1).max()
    lead = (wide["bucket"] == 1).sum(axis=1) / n.where(n > 0)
    lag = (wide["bucket"] == -1).sum(axis=1) / n.where(n > 0)
    res = {}
    for pair, f in feats.items():
        g = f.set_index("date")
        res[pair] = pd.DataFrame({
            "date": g.index,
            "sel_bucket": wide["bucket"][pair].reindex(g.index).to_numpy(),
            "sel_med_qv": wide["med_qv"][pair].reindex(g.index).to_numpy(),
            "sel_liq_pct": liq_pct[pair].reindex(g.index).to_numpy(),
            "sel_rs_pct": rs_pct[pair].reindex(g.index).to_numpy(),
            "sel_pot_long": pot_long[pair].reindex(g.index).to_numpy(),
            "sel_pot_short": pot_short[pair].reindex(g.index).to_numpy(),
            "sel_lead": lead.reindex(g.index).to_numpy(),
            "sel_lag": lag.reindex(g.index).to_numpy(),
            "sel_n": n.reindex(g.index).to_numpy(),
            "sel_adr": g["adr"].to_numpy(),
            "sel_ema_ext": g["ema_ext"].to_numpy(),
        }).reset_index(drop=True)
    return res


def row_masks(df: DataFrame, st: dict) -> tuple[pd.Series, pd.Series, pd.Series]:
    """对已对齐 sel_*_1d 列的 1 小时 K 线，给出（允许做多, 允许做空, fw_priority）。缺数据的行判为不允许。"""
    rules = set(st["rules"])
    g = lambda c: pd.to_numeric(df.get(c + "_1d", pd.Series(np.nan, index=df.index)), errors="coerce")
    close = df["close"].astype(float)
    ok_l = pd.Series(True, index=df.index)
    ok_s = pd.Series(True, index=df.index)
    n_ok = g("sel_n") >= float(st["min_universe"])
    if "liquidity" in rules:
        liq = n_ok & (g("sel_liq_pct") <= float(st["liquidity"]["top_pct"]) / 100)
        mq = st["liquidity"]["min_quote_volume"]
        if mq is not None:
            liq &= g("sel_med_qv") >= float(mq)
        ok_l &= liq
        ok_s &= liq
    if "trend" in rules:
        ok_l &= g("sel_bucket") == 1
        ok_s &= g("sel_bucket") == -1
    if "potent" in rules:
        ok_l &= n_ok & (g("sel_pot_long") == 1)
        ok_s &= n_ok & (g("sel_pot_short") == 1)
    adr = g("sel_adr")
    if "extension" in rules:
        ema = g("sel_ema_ext")
        k = float(st["extension"]["max_ext_adr"])
        ok_l &= close <= ema * (1 + k * adr)
        ok_s &= close >= ema * (1 - k * adr)
    if "stop_cap" in rules and "fw_stop" in df:
        dist = (close - pd.to_numeric(df["fw_stop"], errors="coerce")).abs() / close
        cap = np.minimum(float(st["stop_cap"]["adr_frac"]) * adr, float(st["stop_cap"]["max_stop_pct"]) / 100)
        ok = dist <= cap
        ok_l &= ok
        ok_s &= ok
    if "breadth" in rules:
        ok_l &= n_ok & (g("sel_lead") >= float(st["breadth"]["long_min"]))
        ok_s &= n_ok & (g("sel_lag") >= float(st["breadth"]["short_min"]))
    prio = pd.Series(np.nan, index=df.index)
    if "priority" in rules:
        liq_s = (1 - g("sel_liq_pct")).fillna(0)
        rs = g("sel_rs_pct")
        prio_l = liq_s + (1 - rs).fillna(0)
        prio_s = liq_s + rs.fillna(0)
        prio = prio_l.where(df.get("enter_long", 0) == 1, prio_s)
    return ok_l.fillna(False).astype(bool), ok_s.fillna(False).astype(bool), prio


def align_daily(df: DataFrame, tab: DataFrame, timeframe: str) -> DataFrame:
    """把日线结果对齐到小周期 K 线（列名加 _1d）。与 freqtrade merge_informative_pair 的时点相同：
    D 日的值从 D 日最后一根小周期 K 线（与日线同时收盘）开始可用，之后向前填充。用 merge_asof，小周期数据从哪天开始都能对齐。"""
    from freqtrade.exchange import timeframe_to_minutes
    # pandas 3：freqtrade 的时间戳是毫秒单位，加 Timedelta 后可能变成微秒；merge_asof 要求两边单位完全一致，统一成纳秒。
    t = tab.copy()
    t["_avail"] = (pd.to_datetime(t["date"], utc=True).dt.as_unit("ns") + pd.Timedelta(days=1)
                   - pd.Timedelta(minutes=timeframe_to_minutes(timeframe))).dt.as_unit("ns")
    t = t.drop(columns=["date"]).sort_values("_avail")
    t.columns = [c if c == "_avail" else f"{c}_1d" for c in t.columns]
    left = pd.DataFrame({"_d": pd.to_datetime(df["date"], utc=True).dt.as_unit("ns"), "_i": np.arange(len(df))}).sort_values("_d")
    m = pd.merge_asof(left, t, left_on="_d", right_on="_avail", direction="backward")
    m = m.sort_values("_i").drop(columns=["_d", "_i", "_avail"])
    m.index = df.index
    return m


class SelectionMixin:
    """FrameworkStrategy 的一部分（v2.39）：advise_entry 在策略信号之后调用 self._apply_selection(df, pair)。
    策略可以覆盖 selection_settings() 改默认值（例如 MartinLukML05 默认打开）。"""

    _sel_cache: dict = {}

    def selection_settings(self) -> dict:
        return selection_settings(getattr(self, "config", None))

    def _sel_volume_mode(self, pair: str) -> tuple[float, bool]:
        """日线成交量换算成计价币成交额的方式，与框架 _vol24（VolumePairList 算法）一致。"""
        try:
            ex = getattr(self.dp, "_exchange", None)
            if ex is not None and ex.get_option("ohlcv_volume_currency") != "base":
                return 1.0, True
            if ex is not None and ex.get_option("ohlcv_volume_in_contracts"):
                return float(ex.get_contract_size(pair) or 1.0), False
        except Exception:                                   # noqa: BLE001
            pass
        return 1.0, False

    def _sel_universe(self, pair: str) -> list[str]:
        try:
            wl = list(self.dp.current_whitelist())
        except Exception:                                   # noqa: BLE001
            wl = []
        cls = self.position_class(pair)
        u = [p for p in wl if self.position_class(p) == cls]
        return u if pair in u else [*u, pair]

    def _sel_table(self, pair: str, st: dict) -> DataFrame | None:
        universe = self._sel_universe(pair)
        daily = {}
        for p in universe:
            try:
                d = self.dp.get_pair_dataframe(p, "1d")
            except Exception:                               # noqa: BLE001
                d = None
            if d is not None and not d.empty:
                daily[p] = d
        if pair not in daily:
            return None
        key = (self.position_class(pair), tuple(sorted(daily)), tuple(str(daily[p]["date"].iloc[-1]) for p in sorted(daily)),
               repr(sorted((k, repr(v)) for k, v in st.items())))
        cache = SelectionMixin._sel_cache
        if cache.get("key") != key:
            feats = {p: daily_features(d, st, *self._sel_volume_mode(p)) for p, d in daily.items()}
            pit = getattr(self, "_pit_daily", None)                  # v2.51：回测按当时的条件决定成员池
            elig = {p: e for p, e in ((p, pit(p, d)) for p, d in daily.items()) if e is not None} if pit else {}
            cache.clear()
            cache.update(key=key, table=cross_section(feats, st, elig or None))
        return cache["table"].get(pair)

    def _apply_selection(self, df: DataFrame, pair: str | None) -> DataFrame:
        """选股过滤（默认关闭）：不满足规则的多 / 空信号清掉；打开 priority 时写 fw_priority。"""
        st = self.selection_settings()
        if not st["enabled"] or not pair:
            return df
        if st["classes"] is not None and self.position_class(pair) not in st["classes"]:
            return df
        tab = self._sel_table(pair, st)
        if tab is None:
            logger.warning("选股过滤：取不到 %s 的日线，本轮不开仓", pair)
            ok_l = ok_s = pd.Series(False, index=df.index)
            prio = pd.Series(np.nan, index=df.index)
        else:
            m = align_daily(df, tab, self.timeframe)
            work = df.copy()
            for c in m.columns:
                work[c] = m[c].to_numpy()
            ok_l, ok_s, prio = row_masks(work, st)
            for c in ("sel_bucket_1d", "sel_liq_pct_1d", "sel_lead_1d", "sel_lag_1d"):
                df[c] = work[c]
        el = df["enter_long"] if "enter_long" in df else pd.Series(0, index=df.index)
        drop_l = el.eq(1) & ~ok_l
        drop_s = df["enter_short"].eq(1) & ~ok_s if "enter_short" in df else pd.Series(False, index=df.index)
        if "enter_long" in df:
            df.loc[drop_l, "enter_long"] = 0
        if "enter_short" in df:
            df.loc[drop_s, "enter_short"] = 0
        kept = (df["enter_long"].eq(1) if "enter_long" in df else pd.Series(False, index=df.index)) | \
            (df["enter_short"].eq(1) if "enter_short" in df else False)
        gone = (drop_l | drop_s) & ~kept
        df.loc[gone, "enter_tag"] = ""
        cols = [c for c in ("fw_stop", "fw_entry_cap") if c in df]
        if cols:
            df.loc[gone, cols] = float("nan")
        if "priority" in st["rules"]:
            df["fw_priority"] = prio.where(kept)
        return df
