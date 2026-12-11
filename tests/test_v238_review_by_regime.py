"""v2.38：按开仓时行情状态复盘——研究组合回测结果和 s03ft metrics 都按“行情 × 方向”拆分。"""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research"))

import matrix  # noqa: E402


def frame(rows):
    return pd.DataFrame(rows, columns=["regime", "is_short", "pnl", "R"])


def test_breakdown_by_regime_and_side():
    tf = frame([("u", False, 10.0, 1.0), ("u", False, -5.0, -0.5), ("d", True, 8.0, None),
                ("?", False, -1.0, -0.1), ("", False, 2.0, 0.2)])
    b = matrix.regime_breakdown(tf)
    assert set(b) == {"up·long", "down·short", "unknown·long", "unrecorded·long"}
    assert b["up·long"] == {"count": 2, "sum": 5.0, "win_rate": 0.5, "avg_R": 0.25, "n_R": 2}
    assert b["down·short"]["avg_R"] is None and b["down·short"]["n_R"] == 0      # R 未知不计入平均 R
    assert b["unrecorded·long"]["count"] == 1                                    # v2.36 以前的旧交易


def test_breakdown_empty_or_missing_column():
    assert matrix.regime_breakdown(None) == {}
    assert matrix.regime_breakdown(frame([])) == {}
    assert matrix.regime_breakdown(pd.DataFrame({"pnl": [1.0]})) == {}


def test_entry_regime_reads_plan_field():
    assert matrix._entry_regime("fw|s=99|c=101|t=|e=|m=|n=|g=u|u=mine") == "u"
    assert matrix._entry_regime("fw|s=99|c=101|u=g=d") == ""                     # 用户标签里的 g= 不算
    assert matrix._entry_regime("plain") == ""


def test_metrics_cli_passes_by_regime(monkeypatch, tmp_path):
    monkeypatch.setenv("S03FT_INBOX", str(tmp_path))
    import s03ft.cli as c

    importlib.reload(c)
    (tmp_path / "metrics.json").write_text(json.dumps({"total": {"n": 2}, "by_coin": {},
                                                       "by_regime": {"上涨·long": {"n": 2}}}), "utf-8")
    m = c.metrics_info()
    assert m["ok"] and m["by_regime"] == {"上涨·long": {"n": 2}}
