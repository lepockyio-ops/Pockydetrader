"""固定交易对列表（全市场 + 流动性过滤的配置用）。

所有配置默认用 freqtrade 的动态列表（全市场永续 + 流动性过滤）。运行时由 freqtrade 每 30–60 分钟重新计算；
回测、下载数据、研究矩阵不支持动态列表，需要一份固定列表：

  s03ft pairs freeze --config user_data/config.json      # 用 freqtrade test-pairlist 算出此刻的列表
  → user_data/pairs/<配置名>.json（列表与时间）和 <配置名>.static.json（附加配置：StaticPairList + 这份列表）

研究矩阵（research/matrix.py）发现配置是动态列表时自动附加 <配置名>.static.json；没有就提示先运行 freeze。
注意幸存者偏差：现在满足流动性条件的交易对，过去不一定满足（过去下架或流动性差的币不在里面），回测结果偏乐观。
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


def write(home: Path, config: str | Path, pairs: list[str]) -> Path:
    lst, static = files(home, config)
    lst.parent.mkdir(parents=True, exist_ok=True)
    lst.write_text(json.dumps({"config": str(config), "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                               "pairs": pairs}, ensure_ascii=False, indent=1) + "\n", "utf-8")
    static.write_text(json.dumps({"pairlists": [{"method": "StaticPairList"}], "exchange": {"pair_whitelist": pairs}}), "utf-8")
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
    write(home, config, pairs)
    return pairs
