"""v2.30：美股合约休市时可开仓但单笔风险 × closed_entry_risk_scale（用户设定 0.5）；Nasdaq 财报日历 → 个股事件文件；
事件代码匹配（去符号、HIP-3 前缀、event_aliases）。"""
from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "monitor"))
import equity_events as EQ
import fw_assets as A
from fw_sessions import NyseCalendar
from test_asset_classes import MON_1500, SAT, TSLA, cfg, confirm
from test_framework_guarantees import FakeTrade, tag
from test_framework_guarantees import strat as _strat

CONFIGS = sorted((ROOT / "user_data").glob("config*.json"))


def strat(**cls):
    return _strat(config=cfg(**cls))


def stake(s, pair, now, stop=98.0):
    lev = s.leverage(pair, now, 100.0, 10, 75, tag(stop), "long")
    return s.custom_stake_amount(pair, now, 100.0, 0, 0, 1e9, lev, tag(stop), "long"), lev


# ------------------------------------------------------------------ 休市开仓、风险减半
@pytest.mark.parametrize("f", [c for c in CONFIGS if "private" not in c.name], ids=lambda p: p.name)
def test_configs_allow_closed_entries_at_half_risk(f):
    ue = json.loads(f.read_text("utf-8"))["fw_asset_classes"]["us_equity"]
    assert ue["closed_entry_risk_scale"] == 0.5 and ue["event_aliases"] == {}
    assert ue["flat_before_event"] is True and ue["event_before_min"] == 1440 and ue["event_after_min"] == 60
    A.parse_classes({"fw_asset_classes": {"us_equity": ue}})


def test_default_still_blocks_closed_session():
    assert A.CLASS_DEFAULTS["closed_entry_risk_scale"] is None
    assert not confirm(strat(), SAT)


def test_closed_session_allowed_with_half_stake():
    s = strat(closed_entry_risk_scale=0.5)
    assert confirm(s, SAT)
    assert s.session_scale(TSLA, SAT) == 0.5 and s.session_scale(TSLA, MON_1500) == 1.0
    assert s.session_scale("BTC/USDT:USDT", SAT) == 1.0                      # 加密货币不受影响
    open_st, lev = stake(s, TSLA, MON_1500)
    closed_st, lev2 = stake(s, TSLA, SAT)
    assert lev == lev2 and abs(closed_st / open_st - 0.5) < 1e-9


def test_buffers_inside_session_still_apply():
    s = strat(closed_entry_risk_scale=0.5)
    assert not confirm(s, datetime(2026, 11, 23, 14, 35, tzinfo=UTC))       # 开盘 5 分钟：缓冲内
    assert confirm(s, datetime(2026, 11, 23, 22, 0, tzinfo=UTC))            # 收盘后：休市，可开（风险减半）


def test_bind_records_session_scale():
    s = strat(closed_entry_risk_scale=0.5)
    t = FakeTrade(tag(98.0), 100.0, 1.0, pair=TSLA, leverage=1.0)
    t.open_date_utc = SAT
    s._bind_stop(t)
    assert t.cd.get("fw_session_scale") == 0.5


@pytest.mark.parametrize("bad", [0, 1.5, -0.1, True, "0.5"])
def test_scale_must_be_in_range(bad):
    with pytest.raises(ValueError, match="closed_entry_risk_scale"):
        A.parse_classes(cfg(closed_entry_risk_scale=bad))


@pytest.mark.parametrize("extra", [{"flat_before_gap": True}, {"flat_before_close_min": 10}])
def test_scale_conflicts_with_flat_rules(extra):
    with pytest.raises(ValueError, match="冲突"):
        A.parse_classes(cfg(closed_entry_risk_scale=0.5, **extra))


def test_session_risk_scale_function():
    cal, c = NyseCalendar(), {"closed_entry_risk_scale": 0.5}
    assert A.session_risk_scale(c, cal, SAT) == 0.5 and A.session_risk_scale(c, cal, MON_1500) == 1.0
    assert A.session_risk_scale({"closed_entry_risk_scale": None}, cal, SAT) == 1.0


# ------------------------------------------------------------------ 事件代码匹配
def test_event_symbols():
    assert {"TSLA"} <= A.event_symbols("XYZ-TSLA/USDC:USDC")
    assert "BRKB" in A.event_symbols("BRK.B/USDT:USDT")
    assert "AMD" in A.event_symbols("AMDL/USDT:USDT", {"event_aliases": {"AMDL": "AMD"}})
    assert "AMD" not in A.event_symbols("AMDL/USDT:USDT")
    with pytest.raises(ValueError, match="event_aliases"):
        A.parse_classes(cfg(event_aliases=["AMD"]))


def events_file(tmp_path, evs, gen=None):
    f = tmp_path / "eq.json"
    f.write_text(json.dumps({"generated_at": (gen or MON_1500 - timedelta(hours=1)).isoformat(), "events": evs}), "utf-8")
    return str(f)


def test_events_block_entries_and_flatten(tmp_path):
    t_ev = (MON_1500 + timedelta(hours=6)).isoformat()
    f = events_file(tmp_path, [{"symbol": "tsla", "time_utc": t_ev, "type": "earnings"}])
    s = strat(events_file=f, closed_entry_risk_scale=0.5)
    assert not confirm(s, MON_1500)                                         # 财报前 24 小时内：不开新仓
    assert s._asset_exit(TSLA, MON_1500) == "fw_equity_event:earnings"       # 持仓：财报前平仓
    assert confirm(s, MON_1500 - timedelta(days=2))


def test_alias_maps_leveraged_product_to_underlying_events(tmp_path):
    pair = "AMDL/USDT:USDT"
    f = events_file(tmp_path, [{"symbol": "AMD", "time_utc": (MON_1500 + timedelta(hours=3)).isoformat(), "type": "earnings"}])
    base = {"pairs": [TSLA, pair], "events_file": f}
    assert confirm(strat(**base), MON_1500, pair=pair)
    assert not confirm(strat(**base, event_aliases={"AMDL": "AMD"}), MON_1500, pair=pair)


def test_events_file_from_env(tmp_path, monkeypatch):
    f = events_file(tmp_path, [{"symbol": "TSLA", "time_utc": (MON_1500 + timedelta(hours=3)).isoformat(), "type": "earnings"}])
    monkeypatch.setenv("S03_EQUITY_EVENTS_FILE", f)
    assert not confirm(strat(), MON_1500)


# ------------------------------------------------------------------ Nasdaq 财报日历
ROWS = [{"symbol": "AVGO", "time": "time-after-hours", "name": "Broadcom Inc."},
        {"symbol": "CHWY", "time": "time-pre-market", "name": "Chewy"},
        {"symbol": "BRK.B", "time": "time-not-supplied", "name": "Berkshire"}]


def test_rows_to_events_timing():
    evs = EQ.rows_to_events(date(2026, 12, 9), ROWS)                      # 冬令时：美东 = UTC−5
    got = {(e["symbol"], e["time_utc"]) for e in evs}
    assert ("AVGO", "2026-12-09T21:00:00Z") in got and ("CHWY", "2026-12-09T13:00:00Z") in got
    assert {("BRK.B", "2026-12-09T13:00:00Z"), ("BRK.B", "2026-12-09T21:00:00Z")} <= got      # 时间未知：两个都写
    summer = EQ.rows_to_events(date(2026, 7, 15), ROWS[:1])                # 夏令时：美东 = UTC−4
    assert summer[0]["time_utc"] == "2026-07-15T20:00:00Z"
    assert all(e["type"] == "earnings" and e["source"] == "nasdaq" for e in evs)


def test_merge_replaces_fetched_days_keeps_rest():
    now = datetime(2026, 12, 8, tzinfo=UTC)
    prev = {"events": [{"symbol": "OLD", "time_utc": "2026-12-01T21:00:00Z", "date_et": "2026-12-01"},
                       {"symbol": "STALE", "time_utc": "2026-12-09T21:00:00Z", "date_et": "2026-12-09"}]}
    new = EQ.merge(prev, {"2026-12-09": EQ.rows_to_events(date(2026, 12, 9), ROWS[:1])}, now, None)
    syms = [e["symbol"] for e in new["events"]]
    assert "OLD" in syms and "STALE" not in syms and "AVGO" in syms
    assert [e["symbol"] for e in EQ.merge(prev, {}, now, 3)["events"]] == ["STALE"]


def test_sanity_flags_empty_weekdays():
    days = {f"2026-12-{d:02d}": [] for d in (7, 8, 9)}                     # 周一到周三都空
    assert EQ.sanity(days)
    assert not EQ.sanity({"2026-12-05": [], "2026-12-06": [], "2026-12-07": [{"x": 1}]})


def test_main_writes_file_readable_by_framework(tmp_path, monkeypatch):
    out = tmp_path / "equity_events.json"
    fake = lambda d: ROWS if d.weekday() < 5 else []
    rc = EQ.main(["--out", str(out), "--days", "6", "--sleep", "0"], fetch=fake)
    assert rc == 0
    info = A.load_equity_events(str(out))
    assert info["error"] is None and any(e[0] == "BRKB" for e in info["events"])


def test_main_keeps_previous_on_failure(tmp_path):
    out = tmp_path / "equity_events.json"
    assert EQ.main(["--out", str(out), "--days", "3", "--sleep", "0"], fetch=lambda d: ROWS) == 0
    n = len(json.loads(out.read_text())["events"])

    def boom(d):
        raise RuntimeError(f"{d}: down")
    assert EQ.main(["--out", str(out), "--days", "3", "--sleep", "0"], fetch=boom) == 1
    assert len(json.loads(out.read_text())["events"]) == n


def test_s03ft_status_reports_equity_events(tmp_path, monkeypatch):
    import s03ft.cli as C
    out = tmp_path / "eq.json"
    EQ.main(["--out", str(out), "--days", "8", "--sleep", "0"], fetch=lambda d: ROWS)
    info = C.equity_events_info(out)
    assert info["ok"] and info["events"] > 0
    assert not C.equity_events_info(tmp_path / "missing.json")["ok"]
    assert "equity-events" in C.JOBS


def test_research_notes_equity_events(tmp_path):
    sys.path.insert(0, str(ROOT / "research"))
    import matrix as M
    assert "没有美股财报日历" in M.equity_events_notes("")[0]
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"events": [{"date_et": "2026-10-01"}]}), "utf-8")
    assert "前视" in M.equity_events_notes(str(f))[0]
