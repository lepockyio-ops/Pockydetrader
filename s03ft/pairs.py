"""固定交易对列表（全市场 + 流动性过滤的配置用）。

所有配置默认用 freqtrade 的动态列表（全市场永续 + 流动性过滤）。运行时由 freqtrade 每 30–60 分钟重新计算；
回测、下载数据、研究矩阵不支持动态列表，需要一份固定列表：

  s03ft pairs freeze --config user_data/config.json      # 用 freqtrade test-pairlist 算出此刻的列表
  → user_data/pairs/<配置名>.json（列表与时间）和 <配置名>.static.json（附加配置：StaticPairList + 这份列表）

研究矩阵（research/matrix.py）发现配置是动态列表时自动附加 <配置名>.static.json；没有就提示先运行 freeze。
幸存者偏差：现在满足流动性条件的交易对，过去不一定满足。固定列表里另存了可以按历史重现的条件（fw_pit_filters：
24 小时成交额、上市天数），回测时框架按每个时点的条件屏蔽信号；已下架的币仍不在样本里（偏乐观），研究结果会记下这一条。
v2.51：冻结时默认放宽这两个条件（成交额下限 0、不按上市天数过滤），把现在不活跃、过去可能活跃的币也收进来，
再由回测按当时的条件过滤（信号、选币排名、市场广度的成员池都按当时的条件）。--current 保留旧行为（按此刻的条件冻结）。
"""
from __future__ import annotations

import datetime as _dt
import json
import subprocess
from pathlib import Path


def is_dynamic(cfg: dict) -> bool:
    return any((p or {}).get("method") != "StaticPairList" for p in (cfg.get("pairlists") or [{"method": "StaticPairList"}]))


def files(home: Path, config: str | Path) -> tuple[Path, Path]:
    stem = Path(config).stem
    d = home / "user_data" / "pairs"
    return d / f"{stem}.json", d / f"{stem}.static.json"


def pit_filters(cfg: dict) -> dict:
    """配置里能按历史重现的流动性条件（v2.29，审查高 1）：24 小时成交额下限、上市天数下限。
    价差（SpreadFilter）、价格精度（PriceFilter）没有历史数据，回测里无法按当时重现。"""
    out = {}
    for p in cfg.get("pairlists") or []:
        if p.get("method") == "VolumePairList" and p.get("min_value"):
            out["min_quote_volume"] = float(p["min_value"])
        if p.get("method") == "AgeFilter" and p.get("min_days_listed"):
            out["min_days_listed"] = int(p["min_days_listed"])
    return out


def relax_pairlists(pairlists: list) -> list:
    """v2.51（幸存者偏差）：冻结用的交易对筛选：去掉能按历史重现的两个条件（成交额下限、上市天数），
    其余（数量上限、排序、价格精度、价差等）保留。这两个条件改由回测按每个时点重现（fw_pit_filters）。"""
    out = []
    for p in pairlists or []:
        p = dict(p or {})
        if p.get("method") == "AgeFilter":
            continue
        if p.get("method") == "VolumePairList" and p.get("min_value"):
            p["min_value"] = 0
        out.append(p)
    return out


def _load(home: Path, path: str | Path) -> dict:
    try:
        return json.loads(Path(home / path if not Path(path).is_absolute() else path).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def write(home: Path, config: str | Path, pairs: list[str], filters: dict | None = None, relaxed: bool = False) -> Path:
    lst, static = files(home, config)
    lst.parent.mkdir(parents=True, exist_ok=True)
    lst.write_text(json.dumps({"config": str(config), "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                               "pairs": pairs}, ensure_ascii=False, indent=1) + "\n", "utf-8")
    ov = {"pairlists": [{"method": "StaticPairList"}], "exchange": {"pair_whitelist": pairs},
          "fw_pairs_frozen_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
          "fw_pairs_relaxed": bool(relaxed)}           # v2.51：冻结时是否放宽了成交额和上市天数
    if filters:
        ov["fw_pit_filters"] = filters                  # 回测里按当时的成交额与上市天数屏蔽信号（framework_base._pit_ok）
    static.write_text(json.dumps(ov), "utf-8")
    return static


def freeze(home: Path, config: str | Path, extra: list[str], current: bool = False) -> list[str]:
    """current=False（默认，v2.51）：放宽成交额下限和上市天数后冻结；current=True：按此刻的条件冻结（旧行为）。
    条件取自最后一个写了 pairlists 的配置（主配置或附加配置），fw_pit_filters 也从它提取。"""
    cfgs = [_load(home, config), *(_load(home, c) for c in extra)]
    cfg = next((c for c in reversed(cfgs) if c.get("pairlists")), cfgs[0])
    cmd = ["freqtrade", "test-pairlist", "-c", str(config)]
    for c in extra:
        cmd += ["-c", c]
    tmp = None
    if not current and cfg.get("pairlists"):
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix="s03-freeze-", suffix=".json")
        with open(fd, "w", encoding="utf-8") as f:
            json.dump({"pairlists": relax_pairlists(cfg["pairlists"])}, f)
        cmd += ["-c", tmp]
    try:
        r = subprocess.run(cmd + ["--print-json"], cwd=home, capture_output=True, text=True)
    finally:
        if tmp:
            Path(tmp).unlink(missing_ok=True)
    lines = [x for x in (r.stdout or "").strip().splitlines() if x.startswith("[")]
    if r.returncode != 0 or not lines:
        raise RuntimeError(f"test-pairlist 失败：{(r.stderr or '')[-400:]}")
    pairs = json.loads(lines[-1])
    write(home, config, pairs, pit_filters(cfg), relaxed=not current)
    return pairs
