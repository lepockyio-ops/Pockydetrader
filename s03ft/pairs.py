"""固定交易对列表（全市场 + 流动性过滤的配置用）。

所有配置默认用 freqtrade 的动态列表（全市场永续 + 流动性过滤）。运行时由 freqtrade 每 30–60 分钟重新计算；
回测、下载数据、研究矩阵不支持动态列表，需要一份固定列表：

  s03ft pairs freeze --config user_data/config.json      # 用 freqtrade test-pairlist 算出此刻的列表
  → user_data/pairs/<配置名>.json（列表与时间）和 <配置名>.static.json（附加配置：StaticPairList + 这份列表）

研究矩阵（research/matrix.py）发现配置是动态列表时自动附加 <配置名>.static.json；没有就提示先运行 freeze。
幸存者偏差：现在满足流动性条件的交易对，过去不一定满足。固定列表里另存了可以按历史重现的条件（fw_pit_filters：
24 小时成交额、上市天数），回测时框架按每个时点的条件屏蔽信号；已下架的币仍不在样本里（偏乐观），研究结果会记下这一条。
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


def write(home: Path, config: str | Path, pairs: list[str], filters: dict | None = None) -> Path:
    lst, static = files(home, config)
    lst.parent.mkdir(parents=True, exist_ok=True)
    lst.write_text(json.dumps({"config": str(config), "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                               "pairs": pairs}, ensure_ascii=False, indent=1) + "\n", "utf-8")
    ov = {"pairlists": [{"method": "StaticPairList"}], "exchange": {"pair_whitelist": pairs},
          "fw_pairs_frozen_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")}
    if filters:
        ov["fw_pit_filters"] = filters                  # 回测里按当时的成交额与上市天数屏蔽信号（framework_base._pit_ok）
    static.write_text(json.dumps(ov), "utf-8")
    return static


def freeze(home: Path, config: str | Path, extra: list[str]) -> list[str]:
    cmd = ["freqtrade", "test-pairlist", "-c", str(config)]
    for c in extra:
        cmd += ["-c", c]
    r = subprocess.run(cmd + ["--print-json"], cwd=home, capture_output=True, text=True)
    lines = [x for x in (r.stdout or "").strip().splitlines() if x.startswith("[")]
    if r.returncode != 0 or not lines:
        raise RuntimeError(f"test-pairlist 失败：{(r.stderr or '')[-400:]}")
    pairs = json.loads(lines[-1])
    try:
        cfg = json.loads(Path(home / config if not Path(config).is_absolute() else config).read_text("utf-8"))
    except (OSError, ValueError):
        cfg = {}
    write(home, config, pairs, pit_filters(cfg))
    return pairs
