"""v2.31：按审查修复 v2.30 的美股休市开仓与财报日历，以及 v2.29 遗留的两项。
- 中 1：财报在休市时段 → 禁止开仓延续到下次开盘缓冲结束；
- 中 2：休市可开仓时，开盘前 / 收盘后的缓冲与时段内对称；
- 中 3：休市开仓定仓用 max(止损距离, closed_gap_floor_pct 3%，用户设定)；
- 中 4：严重抓取失败不刷新 generated_at；Low：只有近 3 个交易日失败或失败超过 5 天才算失败；研究提示检查覆盖范围；
- 快照与按当时可见的历史（first_seen / dropped_after）；
- 遗留 2：总开关一次批量取价、不重试；遗留 3：注定被拒的高优先级信号不占名额。"""
from __future__ import annotations

import gzip
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "monitor"))
import equity_events as EQ
import framework_base as F
import fw_assets as A
from fw_sessions import NyseCalendar
from test_asset_classes import TSLA, cfg, confirm
from test_framework_guarantees import NOW, FakeTrade, tag
from test_framework_guarantees import strat as _strat

CAL = NyseCalendar()
CLOSED = {"closed_entry_risk_scale": 0.5, "closed_gap_floor_pct": 3.0}
# 2026-12-09 周三，冬令时：开盘 14:30Z，收盘 21:00Z
D = lambda h, m=0, day=9: datetime(2026, 12, day, h, m, tzinfo=UTC)


def strat(**cls):
    return _strat(config=cfg(**{**CLOSED, **cls}))


def full(**kw):
    return A.parse_classes(cfg(**{**CLOSED, **kw}))["us_equity"]


# ------------------------------------------------------------------ 中 2：缓冲对称
@pytest.mark.parametrize("t,why", [(D(14, 14), None), (D(14, 16), "开盘前缓冲"), (D(14, 29), "开盘前缓冲"),
                                   (D(14, 31), "开盘缓冲"), (D(14, 46), None), (D(20, 50), "收盘缓冲"),
                                   (D(21, 0), "收盘后缓冲"), (D(21, 14), "收盘后缓冲"), (D(21, 16), None)])
def test_buffers_symmetric_around_open_and_close(t, why):
    assert A.entry_block(full(), CAL, t) == why


def test_after_close_buffer_on_weekend_and_early_close():
    c = full()
    assert A.entry_block(c, CAL, datetime(2026, 12, 12, 15, 0, tzinfo=UTC)) is None               # 周六
    fri_early = datetime(2026, 11, 27, 18, 5, tzinfo=UTC)                                          # 感恩节次日 18:00Z 提前收盘
    assert A.entry_block(c, CAL, fri_early) == "收盘后缓冲"
    assert CAL.prev_close(D(15)) == D(21, day=8)


def test_old_rule_still_blocks_closed():
    assert A.entry_block(full(closed_entry_risk_scale=None), CAL, D(23)) == "休市"


# ------------------------------------------------------------------ 中 1：休市事件延续到下次开盘缓冲结束
def test_after_hours_earnings_block_until_next_open_buffer():
    c = full()
    ev = [("AVGO", D(21), "earnings")]                                       # 16:00 美东盘后财报
    for t in (D(22, 1), D(23, 59), D(14, 30, day=10), D(14, 44, day=10)):
        assert A.event_hit(c, ev, {"AVGO"}, t, cal=CAL), t
    assert A.event_hit(c, ev, {"AVGO"}, D(14, 46, day=10), cal=CAL) is None
    assert A.event_hit(c, ev, {"AVGO"}, D(22, 1)) is None                   # 不传日历：旧行为（只到 t + 60 分钟）


def test_friday_after_hours_earnings_block_whole_weekend():
    c = full()
    ev = [("X", D(21, day=11), "earnings")]                                  # 周五盘后
    assert A.event_hit(c, ev, {"X"}, datetime(2026, 12, 13, 12, tzinfo=UTC), cal=CAL)        # 周日
    assert A.event_hit(c, ev, {"X"}, D(14, 50, day=14), cal=CAL) is None                     # 周一开盘缓冲后


def test_in_session_event_keeps_short_window():
    c = full()
    ev = [("X", D(17), "earnings")]
    assert A.event_hit(c, ev, {"X"}, D(18, 1), cal=CAL) is None


def test_framework_uses_extended_event_window(tmp_path):
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"generated_at": D(12).isoformat(),
                             "events": [{"symbol": "TSLA", "time_utc": "2026-12-09T21:00:00Z", "type": "earnings"}]}), "utf-8")
    s = strat(events_file=str(f))
    assert not confirm(s, D(23))
    assert confirm(s, D(15, day=10))


# ------------------------------------------------------------------ 中 3：跳空下限
def stake(s, now, stop):
    lev = s.leverage(TSLA, now, 100.0, 10, 75, tag(stop), "long")
    return s.custom_stake_amount(TSLA, now, 100.0, 0, 0, 1e9, lev, tag(stop), "long"), lev


def test_gap_floor_shrinks_closed_session_stake():
    s = strat()
    sat = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
    open_st, lev = stake(s, D(17), 99.0)                                    # 止损 1%，交易时段
    closed_st, lev2 = stake(s, sat, 99.0)
    fw = s.fw_for(TSLA)
    unit = lambda d: 1 / (d + fw["round_trip_cost"] + min(fw["funding_est"], fw["funding_cap_frac_of_stop"] * d))
    assert closed_st / open_st == pytest.approx(0.5 * unit(0.03) / unit(0.01))
    assert lev == lev2                                                       # 杠杆仍按真实止损距离
    wide_open, _ = stake(s, D(17), 97.0)                                     # 止损 3%：下限不起作用
    wide_closed, _ = stake(s, sat, 97.0)
    assert wide_closed / wide_open == pytest.approx(0.5)


def test_gap_loss_bounded():
    """止损 0.8%，开盘跳空 5%：v2.30 亏损 ≈ 3.1R，v2.31 ≈ 0.83R（不计成本）。"""
    assert 0.5 * 0.05 / 0.008 == pytest.approx(3.125)
    assert 0.5 * 0.05 / A.sizing_distance({"closed_gap_floor_pct": 3.0}, 0.5, 0.008) == pytest.approx(0.8333, abs=1e-3)
    assert A.sizing_distance({"closed_gap_floor_pct": 3.0}, 1.0, 0.008) == 0.008


@pytest.mark.parametrize("bad", [0, 60, True, "3"])
def test_gap_floor_validated(bad):
    with pytest.raises(ValueError, match="closed_gap_floor_pct"):
        A.parse_classes(cfg(closed_gap_floor_pct=bad))


@pytest.mark.parametrize("f", [c for c in sorted((ROOT / "user_data").glob("config*.json")) if "private" not in c.name],
                         ids=lambda p: p.name)
def test_configs_have_gap_floor(f):
    assert json.loads(f.read_text("utf-8"))["fw_asset_classes"]["us_equity"]["closed_gap_floor_pct"] == 3.0


# ------------------------------------------------------------------ 中 4 与 Low：新鲜度、失败阈值
ROWS = [{"symbol": "AVGO", "time": "time-after-hours"}]


def run(out, fetch, days=8, extra=()):
    return EQ.main(["--out", str(out), "--days", str(days), "--sleep", "0", *extra], fetch=fetch)


def test_critical_failure_keeps_generated_at(tmp_path):
    out = tmp_path / "e.json"
    assert run(out, lambda d: ROWS) == 0
    g = json.loads(out.read_text())["generated_at"]

    def boom(d):
        raise RuntimeError("down")
    import time
    time.sleep(1.1)
    assert run(out, boom) == 1
    d = json.loads(out.read_text())
    assert d["generated_at"] == g and d["last_attempt_at"] != g and d["failed_dates"]


def test_far_single_failure_is_not_critical(tmp_path):
    out = tmp_path / "e.json"
    today = datetime.now(UTC).astimezone(EQ.ET).date()
    far = today + timedelta(days=15)

    def f(d):
        if d == far:
            raise RuntimeError("x")
        return ROWS
    assert run(out, f, days=20) == 0
    d = json.loads(out.read_text())
    assert d["failed_dates"] == [far.isoformat()] and "last_attempt_at" not in d


def test_critical_rule():
    wed = date(2026, 12, 9)
    assert EQ.critical([date(2026, 12, 11)], wed)                            # 未来 3 个交易日内
    assert not EQ.critical([date(2026, 12, 14)], wed)
    assert EQ.critical([wed + timedelta(days=i) for i in range(8, 14)], wed)  # 超过 5 天


def test_first_seen_preserved_across_runs(tmp_path):
    out = tmp_path / "e.json"
    run(out, lambda d: ROWS, days=2)
    fs = {(e["symbol"], e["time_utc"]): e["first_seen"] for e in json.loads(out.read_text())["events"]}
    import time
    time.sleep(1.1)
    run(out, lambda d: ROWS, days=2)
    fs2 = {(e["symbol"], e["time_utc"]): e["first_seen"] for e in json.loads(out.read_text())["events"]}
    assert fs == fs2


def test_research_note_checks_coverage(tmp_path):
    sys.path.insert(0, str(ROOT / "research"))
    import matrix as M
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"events": [{"date_et": "2026-11-20"}]}), "utf-8")
    notes = M.equity_events_notes(str(f), "20261001-20261201")
    assert any("没有覆盖" in n for n in notes)
    assert not any("没有覆盖" in n for n in M.equity_events_notes(str(f), "20261121-20261201"))


# ------------------------------------------------------------------ 快照与按当时可见
def snap(d, gen, evs, lo, hi):
    p = d / f"equity_events_{gen[:10].replace('-', '')}.json.gz"
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        json.dump({"generated_at": gen, "fetched_from": lo, "fetched_until": hi, "failed_dates": [], "events": evs}, fh)


def test_build_pit_first_seen_and_dropped(tmp_path):
    e = lambda s, day: {"symbol": s, "time_utc": f"2026-12-{day:02d}T21:00:00Z", "date_et": f"2026-12-{day:02d}",
                        "type": "earnings"}
    snap(tmp_path, "2026-12-01T06:40:00Z", [e("A", 10)], "2026-12-01", "2026-12-15")
    snap(tmp_path, "2026-12-02T06:40:00Z", [e("A", 10), e("B", 12)], "2026-12-02", "2026-12-16")
    snap(tmp_path, "2026-12-03T06:40:00Z", [e("B", 12), e("A", 17)], "2026-12-03", "2026-12-17")   # A 改期到 17 日
    out = tmp_path / "pit.json"
    assert EQ.main(["--build-pit", str(tmp_path), "--out", str(out)]) == 0
    d = json.loads(out.read_text())
    by = {(x["symbol"], x["date_et"]): x for x in d["events"]}
    assert d["pit"] and d["snapshots"] == 3
    assert by[("B", "2026-12-12")]["first_seen"] == "2026-12-02T06:40:00Z" and "dropped_after" not in by[("B", "2026-12-12")]
    assert by[("A", "2026-12-10")]["dropped_after"] == "2026-12-03T06:40:00Z"
    info = A.load_equity_events(str(out))
    c = {"event_before_min": 1440 * 20, "event_after_min": 60}
    assert A.event_hit(c, info["events"], {"B"}, datetime(2026, 12, 1, 12, tzinfo=UTC)) is None     # 当时还看不到
    assert A.event_hit(c, info["events"], {"B"}, datetime(2026, 12, 2, 12, tzinfo=UTC))
    assert A.event_hit(c, info["events"], {"A"}, datetime(2026, 12, 2, 12, tzinfo=UTC))[1].day == 10
    assert A.event_hit(c, info["events"], {"A"}, datetime(2026, 12, 4, 12, tzinfo=UTC))[1].day == 17  # 改期后只看新日期


def test_snapshot_written_only_when_ok(tmp_path):
    out, sd = tmp_path / "e.json", tmp_path / "snaps"
    run(out, lambda d: ROWS, days=2, extra=("--snapshot-dir", str(sd)))
    assert len(list(sd.glob("*.json.gz"))) == 1


def test_s03ft_pit_command(tmp_path):
    import s03ft.cli as C
    sub = C.build_parser()._subparsers._group_actions[0].choices["equity-events"]
    assert "pit" in next(a for a in sub._actions if a.dest == "sub").choices


# ------------------------------------------------------------------ 遗留 2：批量取价
def test_live_prices_single_batch_no_retry():
    t1, t2 = FakeTrade(tag(99.0), 100.0, 1.0), FakeTrade(tag(99.0), 100.0, 1.0, pair="ETH/USDT:USDT")
    for t in (t1, t2):
        t.calc_profit = lambda px: (px - 100.0) * 1.0
    s = _strat(open_trades=[t1, t2])
    calls = []
    api = SimpleNamespace(has={"fetchTickers": True},
                          fetch_tickers=lambda ps: calls.append(list(ps)) or {"BTC/USDT:USDT": {"last": 95.0}})
    s.dp._exchange = SimpleNamespace(_api=api)
    s.dp.ticker = lambda p: pytest.fail("不应逐个请求（带重试）")
    s.dp.get_analyzed_dataframe = lambda p, tf: (__import__("pandas").DataFrame({"close": [100.0]}), None)
    assert s._equity_with_upnl() == pytest.approx(10_000 - 5)              # ETH 没有行情：收盘价
    assert len(calls) == 1 and sorted(calls[0]) == ["BTC/USDT:USDT", "ETH/USDT:USDT"]

    def boom(ps):
        raise TimeoutError
    api.fetch_tickers = boom
    assert s._equity_with_upnl() == pytest.approx(10_000)


# ------------------------------------------------------------------ 遗留 3：名额预检查
def test_doomed_higher_priority_signals_do_not_hold_slots():
    F.FrameworkStrategy._signal_reg = {}
    t = int((NOW - timedelta(minutes=15)).timestamp())
    s = _strat({"max_positions": {"crypto": 5, "us_equity": 5}})
    s.dp.current_whitelist = lambda: ["A/USDT:USDT", "B/USDT:USDT", "C/USDT:USDT"]
    F.FrameworkStrategy._signal_reg.update({
        "A/USDT:USDT": {t: (5.0, 9e6, False, 100.0, 100.5)},     # 止损在入场价错误一侧：注定被拒
        "B/USDT:USDT": {t: (4.0, 9e6, False, 100.0, 99.9)},      # 止损 0.1%，低于护栏下限（skip 模式：被拒）
        "C/USDT:USDT": {t: (0.0, 1e6, False, 100.0, 98.0)}})
    opens = [FakeTrade(tag(99.0), 100.0, 1.0, pair=f"X{i}/USDT:USDT") for i in range(4)]        # 剩 1 个名额
    plan = F.decode_plan(F.encode_plan(98.0, None, NOW - timedelta(minutes=15)))
    assert F.FW_DEFAULTS["stop_min_mode"] == "skip"
    assert s._priority_reason("C/USDT:USDT", plan, opens, NOW) is None
    F.FrameworkStrategy._signal_reg["B/USDT:USDT"] = {t: (4.0, 9e6, False, 100.0, 99.0)}            # 止损 1%：可能入场
    assert "B/USDT:USDT" in s._priority_reason("C/USDT:USDT", plan, opens, NOW)


def test_news_blocked_signal_does_not_hold_slot(monkeypatch):
    F.FrameworkStrategy._signal_reg = {}
    t = int((NOW - timedelta(minutes=15)).timestamp())
    s = _strat({"max_positions": {"crypto": 5, "us_equity": 5}})
    s.dp.current_whitelist = lambda: ["A/USDT:USDT", "C/USDT:USDT"]
    F.FrameworkStrategy._signal_reg.update({"A/USDT:USDT": {t: (5.0, 9e6, False, 100.0, 98.0)},
                                            "C/USDT:USDT": {t: (0.0, 1e6, False, 100.0, 98.0)}})
    opens = [FakeTrade(tag(99.0), 100.0, 1.0, pair=f"X{i}/USDT:USDT") for i in range(4)]
    plan = F.decode_plan(F.encode_plan(98.0, None, NOW - timedelta(minutes=15)))
    assert "A/USDT:USDT" in s._priority_reason("C/USDT:USDT", plan, opens, NOW)
    monkeypatch.setattr(type(s), "_news_block", lambda self, p, now, short=False: "利空" if p.startswith("A/") else None)
    assert s._priority_reason("C/USDT:USDT", plan, opens, NOW) is None
    assert "A/USDT:USDT" in s._priority_reason("C/USDT:USDT", plan, opens)   # 不给时间：不做时段 / 新闻预检查
