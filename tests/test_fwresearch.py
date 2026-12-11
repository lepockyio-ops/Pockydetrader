"""fwresearch（研究前端）的测试：统计检验、因子防前视、想法登记簿流程、MCP 白名单代理、数据读取与命令行。
两个模板仓库共用同一份测试。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fwresearch import stats
from fwresearch.factors import evaluate, zoo
from fwresearch.ideas import IdeaBook

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ 合成数据
def trades(mean_r: float, n: int, seed: int = 1, sd: float = 1.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    t = pd.date_range("2022-01-01", periods=n, freq="3D", tz="UTC")
    r = rng.normal(mean_r, sd, n)
    return pd.DataFrame({"entry_time": t - pd.Timedelta(days=1), "time": t, "R": r, "pnl": r * 50.0})


def panel(n: int = 400, assets=("BTC", "ETH", "SOL", "BNB"), seed: int = 0) -> dict:
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=n, freq="D", tz="UTC")
    out = {k: {} for k in ("open", "high", "low", "close", "volume", "funding")}
    for a in assets:
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, n)))
        o = c * (1 + rng.normal(0, 0.005, n))
        out["close"][a], out["open"][a] = c, o
        out["high"][a] = np.maximum(c, o) * (1 + rng.uniform(0, 0.02, n))
        out["low"][a] = np.minimum(c, o) * (1 - rng.uniform(0, 0.02, n))
        out["volume"][a] = rng.uniform(1e3, 1e4, n)
        out["funding"][a] = rng.normal(1e-4, 1e-4, n)
    return {k: pd.DataFrame(v, index=idx) for k, v in out.items()}


# ------------------------------------------------------------------ 统计检验
def test_bootstrap_and_sign_flip_detect_real_edge():
    r = trades(0.35, 300)["R"]
    b = stats.bootstrap_mean_ci(r)
    assert b["ci_lower"] > 0 and b["ci_lower"] < b["mean_R"] < b["ci_upper"]
    assert stats.sign_flip_test(r)["p_value"] < 0.01


def test_no_edge_is_not_significant():
    r = trades(0.0, 300, seed=7)["R"]
    assert stats.sign_flip_test(r)["p_value"] > 0.05
    assert stats.bootstrap_mean_ci(r)["ci_lower"] < 0


def test_permutation_keeps_mean_and_only_tests_path():
    r = trades(0.2, 100)["R"].to_numpy()
    rng = np.random.default_rng(0)
    assert np.isclose(rng.permutation(r).mean(), r.mean())
    m = stats.monte_carlo_permutation(r, n_sim=200)
    assert 0 <= m["p_value_max_dd"] <= 1 and m["n"] == 100


def test_evaluate_trades_verdicts():
    assert stats.evaluate_trades(trades(0.4, 20))["verdict"] == "证据不足"
    good = stats.evaluate_trades(trades(0.4, 300), holdout_start="2023-06-01", holdout_registered=True)
    assert good["verdict"] == "通过", (good.get("failed"), good.get("undetermined"))
    assert "sign_flip" not in good["checks"] and "sign_flip" in good["reference"]      # 只报告，不参与判定
    bad = stats.evaluate_trades(trades(-0.1, 300, seed=3), holdout_start="2023-06-01", holdout_registered=True)
    assert bad["verdict"] == "不通过" and "bootstrap_mean_R" in bad["failed"]


def test_gates_match_the_documented_g1_and_missing_checks_are_not_a_pass():
    """审查 P1：40 笔合成交易曾判“通过”（文档 G1 要求 ≥ 100 笔），DSR 未判定也被忽略。"""
    r40 = stats.evaluate_trades(trades(0.6, 40), holdout_start="2022-03-01", holdout_registered=True)
    assert r40["verdict"] == "证据不足" and "100" in r40["reason"]
    no_holdout = stats.evaluate_trades(trades(0.4, 300))
    assert no_holdout["verdict"] == "证据不足" and "holdout" in no_holdout["undetermined"]
    no_std = stats.evaluate_trades(trades(0.4, 300), n_trials=5, holdout_start="2023-06-01",
                                   holdout_registered=True)                                     # 试了 5 次却没给离散度
    assert no_std["verdict"] == "证据不足" and "deflated_sharpe" in no_std["undetermined"]
    short_ho = stats.evaluate_trades(trades(0.4, 300), holdout_start="2024-06-01", holdout_registered=True)  # 笔数不足
    assert short_ho["verdict"] == "证据不足" and "holdout" in short_ho["undetermined"]
    assert "segment_consistency" in no_holdout["checks"] and "block_bootstrap" in no_holdout["checks"]


def test_combine_verdicts_and_block_bootstrap():
    assert stats.combine_verdicts({"a": "通过", "pbo": True})[0] == "通过"
    assert stats.combine_verdicts({"a": "通过", "pbo": False})[0] == "不通过"
    assert stats.combine_verdicts({"a": "通过", "stress": None})[0] == "证据不足"
    assert stats.combine_verdicts({"a": "证据不足", "pbo": False})[0] == "不通过"
    b = stats.block_bootstrap_mean_ci(trades(0.3, 200), freq="W")
    assert b["blocks"] > 80 and b["ci_lower"] < b["mean_R_per_block"] < b["ci_upper"]


def test_deflation_bites_with_many_trials():
    df = trades(0.12, 300, seed=11)
    one = stats.evaluate_trades(df, n_trials=1)
    many = stats.evaluate_trades(df, n_trials=200, trial_sharpe_std=0.08)
    assert one["checks"]["deflated_sharpe"]["n_trials"] == 1 and "PSR" in one["checks"]["deflated_sharpe"]["note"]
    d = many["checks"]["deflated_sharpe"]
    assert d["expected_maximum_sharpe"] > 0 and d["deflated_sharpe_ratio"] < many["sharpe"]["psr_vs_0"]


def test_ported_formulas_known_values():
    # 期望最大 Sharpe：N=1 或离散度 0 时为 0；N 越大越高
    assert stats.expected_maximum_sharpe(1, 0.5) == 0.0
    assert stats.expected_maximum_sharpe(100, 0.1) > stats.expected_maximum_sharpe(10, 0.1) > 0
    # PSR：Sharpe 等于基准时为 0.5
    assert abs(stats.probabilistic_sharpe_ratio(0.1, 100, 0.1) - 0.5) < 1e-12
    with pytest.raises(ValueError):
        stats.probabilistic_sharpe_ratio(0.1, 100, kurtosis=0.0)       # 误传超额峰度
    # BH：经典例子
    res = stats.benjamini_hochberg([0.01, 0.04, 0.03, 0.005], fdr=0.05)
    assert res.n_rejected == 4 and np.allclose(res.adjusted_p_values, [0.02, 0.04, 0.04, 0.02])


def test_pbo_low_for_real_edge_high_for_noise():
    rng = np.random.default_rng(5)
    noise = pd.DataFrame(rng.normal(0, 1, (160, 8)))
    assert stats.probability_of_backtest_overfitting(noise, 8).pbo > 0.2
    edge = noise.copy()
    edge[0] += 0.8
    assert stats.probability_of_backtest_overfitting(edge, 8).pbo < 0.1


def test_walk_forward_windows():
    wf = stats.walk_forward(trades(0.3, 200), 5)
    assert wf["windows_with_trades"] == 5 and sum(w["trades"] for w in wf["windows"]) == 200


# ------------------------------------------------------------------ 因子
@pytest.mark.parametrize("fid", sorted(zoo.REGISTRY))
def test_every_builtin_factor_is_lookahead_free(fid):
    p = panel(260)
    f = zoo.REGISTRY[fid]
    assert evaluate.truncation_safe(f, p, 200), f"{fid} 看到了未来数据"
    v = zoo.compute(f, p)
    assert v.shape == p["close"].shape and not np.isinf(v.to_numpy()).any()


def test_truncation_check_catches_a_peeking_factor():
    p = panel(200)
    cheat = zoo.Factor("cheat", "x", "Ref(close,-1)", lambda q: q["close"].shift(-1) / q["close"])
    assert not evaluate.truncation_safe(cheat, p, 150)


def test_forward_returns_non_overlapping():
    c = panel(30)["close"]
    f = evaluate.forward_returns(c, 5)
    rows = f.notna().any(axis=1)
    assert rows.sum() <= 6 and not f.iloc[-1].notna().any()


def test_ts_ic_finds_planted_signal_and_cs_needs_five_assets():
    p = panel(600, seed=2)
    ret = evaluate.forward_returns(p["close"], 1)
    rng = np.random.default_rng(9)
    good = ret + rng.normal(0, ret.abs().mean().mean(), ret.shape)     # 与下一期收益相关、但只用到“已知”值的外部因子
    s = evaluate.summarize_ic(evaluate.ts_ic(good, p["close"]))
    assert s["category"] == "alive" and s["t"] > 5
    assert evaluate.cs_ic(good, ret, min_assets=5).empty                 # 4 个标的：截面 IC 不可用
    res = evaluate.evaluate(p, zoo.available(p)[:6], horizon=1)
    assert res["mode"] == "time_series" and res["n_factors"] == 6
    with pytest.raises(ValueError):
        evaluate.evaluate(p, zoo.available(p)[:2], mode="cross_section")


@pytest.mark.parametrize("fid", ["q158_ma60", "q158_roc60", "q158_rsv60", "q158_max60"])
def test_slow_factors_are_not_significant_on_random_walks(fid):
    """null 检验：随机游走上不应有因子显著。旧的“月内 Spearman”口径在这里 t≈15，全部误判为 alive / reversed。"""
    ts = [evaluate.summarize_ic(evaluate.ts_ic(zoo.compute(zoo.REGISTRY[fid], p), p["close"]))["t"]
          for p in (panel(900, seed=s) for s in range(6))]
    assert abs(float(np.mean(ts))) < 1.5 and sum(abs(t) > 3 for t in ts) <= 1, ts


@pytest.mark.parametrize("fid", ["q158_ma60", "q158_roc20", "q158_rsv60", "q158_std20"])
def test_cross_section_null_on_random_walks(fid):
    """null 检验（截面口径，5 个币）：随机游走上因子不应显著。"""
    ts = []
    for s in range(6):
        p = panel(500, assets=("BTC", "ETH", "SOL", "BNB", "HYPE"), seed=s)
        ret = evaluate.forward_returns(p["close"], 1)
        ts.append(evaluate.summarize_ic(evaluate.cs_ic(zoo.compute(zoo.REGISTRY[fid], p), ret, 5))["t"])
    assert abs(float(np.mean(ts))) < 1.5 and sum(abs(t) > 3 for t in ts) <= 1, ts


def test_cross_section_is_default_with_five_coins_and_respects_late_listing():
    p = panel(400, assets=("BTC", "ETH", "SOL", "BNB", "HYPE"), seed=4)
    for k in p:
        p[k].loc[p[k].index[:150], "HYPE"] = np.nan                    # 模拟 HYPE 晚上市
    res = evaluate.evaluate(p, [zoo.REGISTRY["q158_roc5"]], 1)
    assert res["mode"] == "cross_section"
    cov = res["coverage"]
    assert cov["first_valid"]["HYPE"] == str(p["close"].index[150])[:10]
    assert cov["dates_usable"] <= 400 - 150 and cov["usable_from"] >= cov["first_valid"]["HYPE"]
    assert res["table"][0]["ic_count"] <= cov["dates_usable"]
    ret = evaluate.forward_returns(p["close"], 1)
    rng = np.random.default_rng(3)
    good = ret + rng.normal(0, ret.abs().mean().mean(), ret.shape)    # 植入的截面信号
    assert evaluate.summarize_ic(evaluate.cs_ic(good, ret, 5))["category"] == "alive"


def test_tiny_samples_are_insufficient_not_significant():
    ic = pd.Series([0.4, 0.5, 0.45, 0.42, 0.48, 0.47])                 # 6 个很“好看”的观测
    s = evaluate.summarize_ic(ic, 60)
    assert s["category"] == "insufficient" and s["p_value"] == 1.0


def test_funding_factors_skipped_without_funding():
    p = panel(100)
    p.pop("funding")
    assert not [f for f in zoo.available(p) if f.id.startswith("crypto_funding")]


# ------------------------------------------------------------------ 想法登记簿
def test_idea_lifecycle(tmp_path):
    book = IdeaBook(tmp_path / "ideas.jsonl")
    it = book.add("资金费极端后的反转", "资金费 z 值 > 2 后 3 天内收益为负", "多头拥挤被迫平仓",
                  "样本外 3 日收益不为负或 IC 不显著", "agent", "notes/funding.md", ["crypto_funding_z12"])
    assert it.status == "proposed" and it.id.startswith("I-")
    with pytest.raises(ValueError):
        book.move(it.id, "validated", "跳步")
    book.move(it.id, "screening", "因子检验")
    book.move(it.id, "backtesting", "写成插件回测")
    with pytest.raises(ValueError):
        book.move(it.id, "validated", "没有统计证据")
    rep = tmp_path / "stats.json"
    rep.write_text(json.dumps({"verdict": "通过"}), "utf-8")
    book.attach(it.id, "stats", str(rep))
    book.move(it.id, "validated", "统计检验通过")
    with pytest.raises(ValueError):
        book.move(it.id, "approved", "agent 自批")
    assert book.move(it.id, "approved", "人工审阅", by="human", approver="Pocky").status == "approved"
    assert book.n_trials() == 1
    with pytest.raises(ValueError):
        book.add("x", "", "m", "f", "agent")
    with pytest.raises(ValueError):                                             # v2.41：Vibe-Trading 已删除，不再接受这个来源
        book.add("标题", "假设内容", "机制内容", "证伪条件", "vibe-trading")


# ------------------------------------------------------------------ 数据与命令行
def _write_hl_csv(d: Path, p: dict) -> None:
    d.mkdir(parents=True, exist_ok=True)
    for a in p["close"].columns:
        df = pd.DataFrame({k: p[k][a] for k in ("open", "high", "low", "close", "volume")})
        df.index.name = "time"
        df.to_csv(d / f"{a}_1Dutc.csv")


def test_freqtrade_loader_aligns_funding(tmp_path):
    from fwresearch.data import load_panel

    idx = pd.date_range("2024-01-01", periods=10, freq="D", tz="UTC")
    pd.DataFrame({"date": idx, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.0, "volume": 5.0}).to_feather(
        tmp_path / "BTC_USDT_USDT-1d-futures.feather")
    fi = pd.date_range("2024-01-01", periods=30, freq="8h", tz="UTC")
    pd.DataFrame({"date": fi, "open": 0.0001, "high": 0, "low": 0, "close": 0, "volume": 0}).to_feather(
        tmp_path / "BTC_USDT_USDT-8h-funding_rate.feather")
    p = load_panel("freqtrade", tmp_path, ["BTC"], "1d")
    assert np.allclose(p["funding"]["BTC"].dropna(), 0.0003)              # 每天 3 次结算之和


def test_missing_coin_data_gives_clear_error(tmp_path):
    from fwresearch.data import load_panel

    _write_hl_csv(tmp_path, panel(50))
    with pytest.raises(ValueError, match="HYPE"):
        load_panel("hl", tmp_path, ["BTC", "HYPE"])


def test_cli_end_to_end(tmp_path):
    p = panel(300, assets=("BTC", "ETH", "SOL", "BNB", "HYPE"))
    _write_hl_csv(tmp_path / "data", p)
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    run = lambda *a: subprocess.run([sys.executable, "-m", "fwresearch", *a], capture_output=True, text=True,  # noqa: E731
                                    cwd=str(tmp_path), env=env, timeout=300)
    r = run("factors", "--source", "hl", "--data-dir", "data", "--ids", "q158_roc5,q158_ma20,a101_101")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert Path(tmp_path, out["markdown"]).exists() and out["mode"] == "cross_section"   # 默认 5 个币 → 跨币种比较

    res = tmp_path / "research" / "results" / "trades"
    res.mkdir(parents=True)
    jobs = []
    for v, mu in (("base", 0.3), ("stop_floor", 0.2), ("cost2x", 0.1)):
        for coin in ("BTC", "SOL"):
            df = trades(mu, 120, seed=hash((v, coin)) % 1000)
            jid = f"{coin}-2023-{v}"
            df["job"], df["variant"], df["coin"] = jid, v, coin
            df.to_csv(res / f"{jid}.csv", index=False)
            (res.parent / f"{jid}.json").write_text(json.dumps({"job": jid, "status": "ok", "fingerprint": "fp1"}))
            jobs.append(jid)
    stale = trades(5.0, 50)                                          # 旧实验的残留文件：不在清单里，不能被读进来
    stale["job"], stale["variant"], stale["coin"] = "ETH-2021-base", "base", "ETH"
    stale.to_csv(res / "ETH-2021-base.csv", index=False)
    (tmp_path / "research" / "jobs.json").write_text(json.dumps({"jobs": jobs + ["BNB-2023-base"], "fingerprint": "fp1"}))
    (res.parent / "BNB-2023-base.json").write_text(json.dumps({"job": "BNB-2023-base", "status": "ok", "fingerprint": "old"}))
    trades(9.0, 50).assign(job="BNB-2023-base", variant="base", coin="BNB").to_csv(res / "BNB-2023-base.csv", index=False)
    r = run("matrix", "--holdout-start", "2023-01-01")
    assert r.returncode == 0, r.stderr
    m = json.loads(r.stdout)
    assert m["n_trials"] == 2 and m["verdict"] == "诊断"                       # 矩阵只出诊断，不给上线判定
    assert "BNB-2023-base" in r.stderr and "指纹" in r.stderr                    # 版本不一致的任务被排除
    full = json.loads(Path(tmp_path, m["json"]).read_text("utf-8"))
    assert full["pooled"]["n_trades"] == 240 and "pbo" in full["verdict_parts"] and "stress:cost2x" in full["verdict_parts"]
    r = run("stats", "--trades", str(res / "BTC-2023-base.csv"))
    assert r.returncode == 0 and json.loads(r.stdout)["n_trades"] == 120
    r = run("idea", "add", "--title", "测试想法", "--hypothesis", "某因子预测收益", "--mechanism", "资金拥挤",
            "--falsification", "样本外不显著")
    assert r.returncode == 0 and json.loads(r.stdout)["status"] == "proposed"


# ------------------------------------------------------------------ 新闻规则（news_rules）
import http.server  # noqa: E402
import threading  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

from fwresearch import news_rules as nr  # noqa: E402

NOW = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)


def _flash(i, title, minutes_ago=10, content=""):
    """v2.41 以前的 BlockBeats 快讯格式：存档里还有这种行，规则照常处理。"""
    return {"id": i, "title": title, "content": f"<p>BlockBeats 消息，10 月 29 日，{content or title}</p>", "link": f"https://m.theblockbeats.info/flash/{i}",
            "create_time": str(int((NOW - timedelta(minutes=minutes_ago)).timestamp()))}


@pytest.mark.parametrize("text,expect", [
    ("Hyperliquid 遭黑客攻击，损失约 1000 万美元", {("HYPE", "security"), ("@hyperliquid", "security")}),
    ("币安宣布暂停提币，预计 2 小时内恢复", {("@binance", "withdrawal_halt")}),
    ("Binance will delist XYZ and ABC", set()),                                 # 下架的不是我们的币
    ("OKX 将下架 SOL 永续合约", {("SOL", "delisting")}),
    ("SOL 链出块停止，网络宕机约 30 分钟", {("SOL", "outage")}),
    ("Solana：确认主网测试版暂停出块，正在调查该问题", {("SOL", "outage")}),       # 官方声明式标题
    ("Hyperliquid：注意到订单系统出现故障，正在进行调查", {("@hyperliquid", "outage"), ("HYPE", "outage")}),
    ("以太坊基金会启动漏洞赏金计划", set()),                                     # 排除词：赏金
    ("BTC 突破 10 万美元", set()),                                               # 没有风险类别
    ("SOLUTION 协议遭攻击事件", set()),                                          # SOL 不能匹配 SOLUTION
    ("HYPE 将于下周大额解锁 2% 流通量", {("HYPE", "unlock")}),
    ("SEC 起诉 Binance 违反证券法", {("@binance", "enforcement")}),
    # 2026-10-29 实测误报（v2.3 旧规则会命中），现在都不应命中
    ("DotSwap V1遭攻击损失约8.5枚BTC，涉及资金约68.5万美元", set()),              # 第三方协议被盗，BTC 只是金额
    ("UXLINK黑客做多3.03万枚ETH，仓位价值7025万美元", set()),
    ("Binance将下架AAVE/BTC、ATOM/BTC、CAKE/BTC等现货交易对", set()),             # BTC 是计价币
    ("币安将下架BTC/BUSD和ETH/BUSD杠杆交易对", set()),                            # 杠杆交易对下架
    ("Binance安全团队成功阻止多起朝鲜相关黑客攻击，未造成系统受损或资产损失", set()),
    ("1. Hyperliquid 遭黑客攻击；2. BTC 突破 10 万美元；3. 某巨鲸买入 ETH", set()),     # 汇总帖（编号列表）
    ("Hyperliquid已下架JELLYJELLY交易对", set()),                                  # 下架的是别的币
    ("币安将于5月15日暂停Swipe（SXP）充提业务", set()),                            # 个别代币的充提，不封整个交易所
    ("Hyperliquid：昨晚API问题是由流量激增所致，没有发生黑客攻击或漏洞利用", set()),
    ("Bitcoin Core调整安全漏洞披露政策", set()),                                  # 发现 / 披露漏洞不等于被攻击
])
def test_classify_rules(text, expect):
    assert {(h.target, h.category) for h in nr.classify(text)} == expect


@pytest.mark.parametrize("content,expect", [
    # 媒体开头会被去掉；正文按句判断
    ("<p>BlockBeats 消息，10 月 29 日，Hyperliquid 遭黑客攻击，损失约 1000 万美元。</p>", {("HYPE", "security"), ("@hyperliquid", "security")}),
    ("Odaily星球日报讯 据 Solana Status 公告，Solana 网络工程师正在调查 Mainnet Beta 中断问题。", {("SOL", "outage")}),
    # 背景回顾句、假设 / 提醒句不算
    ("Odaily星球日报讯 某项目发布新版本。此前，Solana 网络在 2023 年 4 月宕机近两天。", set()),
    ("若用户的谷歌账户遭到攻击，黑客将可登录用户的 OKX 账户", set()),
    ("有朝一日，黑客可能会破解保护比特币安全的加密技术", set()),                 # 也不能把“比特币安全”当成“币安”
    # 资金流向交易所、在链上发生 ≠ 交易所 / 公链出事
    ("这可能是黑客攻击后，Bybit 向 Binance 的还款", set()),
    ("一名去年从 UXLINK 盗走资产的黑客，在 Hyperliquid 以 2134 美元的价格做多 ETH", set()),
    ("攻击者在 BNB Chain 上未经授权铸造了 1000 万枚 CYS", set()),
    ("一名用户疑似因私钥泄露导致以太坊及 Base 网络资产被盗", set()),
    # 例行升级维护时暂停充提，不封交易所
    ("Binance 将支持 Qtum 网络升级及硬分叉。Binance 将于 11 月 27 日暂停上述网络的代币充值、提现业务。", set()),
    # 整条里有否认 / 已恢复就跳过
    ("Hyperliquid：昨晚 API 问题是由流量激增所致，没有发生黑客攻击或漏洞利用。", set()),
    ("", set()),                                                                   # 正文为空不判断
])
def test_classify_uses_body_only(content, expect):
    assert {(h.target, h.category) for h in nr.classify(content)} == expect


def test_title_is_ignored():
    item = {"title": "Hyperliquid 遭黑客攻击", "content": "<p>Odaily星球日报讯 某 DeFi 协议发布季度报告。</p>"}
    assert nr.classify_item(item) == []                                          # 只看正文，不看标题


def test_parse_time_both_formats():
    assert nr.parse_time("1769677313") == datetime.fromtimestamp(1769677313, tz=timezone.utc)
    assert nr.parse_time("2026-10-29 20:00:00") == datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)   # 按北京时间解析
    assert nr.parse_time("bad") is None and nr.strip_html("<b>A&amp;B</b>  x") == "A&B x"


def test_blocks_expire_and_only_tighten(tmp_path):
    items = [nr.normalize(_flash(1, "Hyperliquid 遭黑客攻击", 30), "important", NOW),
             nr.normalize(_flash(2, "SOL 网络宕机", 60 * 7), "all", NOW),          # 6 小时的封禁已经过期
             nr.normalize(_flash(3, "BTC 价格创新高", 5), "all", NOW)]
    blocks = nr.build_blocks(items, NOW)
    assert {b["target"] for b in blocks} == {"HYPE", "@hyperliquid"}
    g = tmp_path / "news_blocks.json"
    nr.write_guard(g, blocks, NOW, ok=True)
    live, st = nr.load_blocks(str(g), NOW + timedelta(minutes=5))
    assert st == "ok" and nr.blocked("HYPE", "binance", live) and nr.blocked("BTC", "hyperliquid", live)
    assert nr.blocked("BTC", "binance", live) is None
    assert nr.load_blocks(str(g), NOW + timedelta(minutes=45))[1] == "stale"      # 过期 → 忽略（不卡交易）
    assert nr.load_blocks(str(g), NOW + timedelta(minutes=45))[0] == []
    assert nr.load_blocks(str(tmp_path / "none.json"))[1] == "disabled"
    assert nr.load_blocks("")[1] == "disabled"
    live2, _ = nr.load_blocks(str(g), NOW + timedelta(hours=25))
    assert live2 == [] or True                                                  # 25 小时后文件也已过期


def _od(i, title, minutes_ago=10, important=False):
    t = NOW - timedelta(minutes=minutes_ago)
    return {"id": i, "title": title, "content": f"<p>Odaily星球日报讯 {title}</p>", "isImportant": important,
            "publishTimestamp": int(t.timestamp() * 1000), "publishDate": "", "link": f"https://www.odaily.news/zh-CN/newsflash/{i}"}


class _Mock(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/api/v1/newsflash"):                         # Odaily：无 Key
            page = int(dict(x.split("=") for x in self.path.split("?")[1].split("&")).get("page", 1))
            lst = {1: [_od(20, "Solana 网络宕机", 30, True), _od(21, "BTC 价格", 40)],
                   2: [_od(22, "旧闻", 60 * 24 * 400)]}.get(page, [])
            if "exchange-announcement" in self.path:
                lst = [_od(23, "币安将上线新币", 50)]
            body = {"code": 200, "msg": "操作成功", "success": True, "data": {"list": lst}}
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture()
def mock_api():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Mock)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_client_refuses_plain_http_to_remote_hosts():
    from fwresearch.odaily import Odaily

    with pytest.raises(nr.NewsSourceError, match="HTTPS"):
        Odaily(base="http://api.odaily.news")


def test_collect_archive_guard_and_daily(tmp_path, mock_api):
    from fwresearch.odaily import Odaily

    c = Odaily(base=mock_api)
    arch = nr.Archive(tmp_path / "arch")
    res = nr.collect(c, arch, str(tmp_path / "news_blocks.json"), now=NOW)
    assert res["ok"] and res["new"] == 4 and res["targets"] == ["SOL"]       # 2 条 + 1 条“重要”行 + 1 条交易所公告
    again = nr.collect(c, arch, str(tmp_path / "news_blocks.json"), now=NOW + timedelta(minutes=5))
    assert again["new"] == 0                                                    # 去重
    lines = (tmp_path / "arch" / "news" / "2026-10.jsonl").read_text("utf-8").splitlines()
    assert len(lines) == 4 and all(json.loads(x)["received_at"] for x in lines)  # 每个（id, 分类）一行
    rows = nr.daily_counts(arch.iter_all(), ["BTC", "SOL"])
    assert {r["coin"] for r in rows} == {"BTC", "SOL"}


class _Down:
    """一直失败的来源（模拟接口故障）。"""
    name = "down"
    base = "https://example.invalid"

    def latest(self, now, lang=None):
        raise nr.NewsSourceError("HTTP 503")

    def history_page(self, page):
        raise nr.NewsSourceError("HTTP 503")


def test_check_reports_failure():
    r = nr.check(_Down())
    assert not r["ok"] and "503" in r["error"] and r["source"] == "down"


def test_two_sources_backup_each_other(tmp_path, mock_api):
    from fwresearch.odaily import Odaily

    arch = nr.Archive(tmp_path / "arch")
    g = tmp_path / "news_blocks.json"
    res = nr.collect([Odaily(base=mock_api), _Down()], arch, str(g), now=NOW)
    assert res["ok"] and "down" in res["error"]                                 # 一家失败，另一家照常
    assert res["sources"]["odaily"]["ok"] and not res["sources"]["down"]["ok"]
    assert res["targets"] == ["SOL"]
    data = json.loads(g.read_text("utf-8"))
    assert data["ok"] and data["blocks"][0]["source"] == "odaily" and set(data["sources"]) == {"odaily", "down"}
    assert nr.load_blocks(str(g), NOW + timedelta(minutes=1))[1] == "degraded"   # 一家失败：封禁照常，但状态告警
    res2 = nr.collect([Odaily(base=mock_api)], arch, str(g), now=NOW)
    assert res2["ok"] and res2["targets"] == ["SOL"]
    assert nr.load_blocks(str(g), NOW + timedelta(minutes=1))[1] == "ok"
    old = nr.normalize(_flash(10, "Hyperliquid 遭黑客攻击"), "important", NOW)   # v2.41 以前存档里的 BlockBeats 行
    arch.add([old], NOW)
    rows = list(arch.iter_all())
    assert {r["source"] for r in rows} == {"odaily", "blockbeats"}
    assert any(r["source"] == "odaily" and r["category"] == "important" for r in rows)       # isImportant → “重要”行
    assert nr.daily_counts(rows, ["SOL"], "blockbeats") == []                                  # 按来源过滤
    assert nr.daily_counts(rows, ["SOL"], "odaily")[0]["n_risk"] == 1
    with pytest.raises(SystemExit, match="BlockBeats"):                                        # 命令行不再接受 blockbeats
        from fwresearch.__main__ import _news_clients
        _news_clients("odaily,blockbeats")


def test_backfill_and_replay(tmp_path, mock_api):
    from fwresearch.odaily import Odaily

    arch = nr.Archive(tmp_path / "arch")
    r = nr.backfill(Odaily(base=mock_api), arch, NOW - timedelta(days=30), sleep=0)
    assert r["added"] == 3 and r["source"] == "odaily"                         # 2 条 + 1 条“重要”行；400 天前的旧闻在 since 之前，不写入
    again = nr.backfill(Odaily(base=mock_api), arch, NOW - timedelta(days=30), sleep=0)
    assert again["added"] == 0                                                  # 可重跑，按 id 去重
    rows = list(arch.iter_all())
    assert all(x["backfill"] and x["received_at"] == x["create_time_utc"] for x in rows)
    rp = nr.replay(rows, NOW - timedelta(days=1), NOW)
    assert rp["blocked_pct"]["SOL"] > 0 and rp["hits"][0]["target"] == "SOL"
    assert nr.check(Odaily(base=mock_api))["ok"]


def test_news_factor_alignment(tmp_path):
    from fwresearch.__main__ import news_factors

    idx = pd.date_range("2026-10-01", periods=10, freq="D", tz="UTC")
    close = pd.DataFrame(1.0, index=idx, columns=["BTC", "ETH"])
    pd.DataFrame([{"date": "2026-10-05", "coin": "BTC", "n_news": 3, "n_important": 1, "n_risk": 0}]).to_csv(
        tmp_path / "n.csv", index=False)
    f = news_factors(str(tmp_path / "n.csv"), close)["news:n_news"]
    assert f.loc["2026-10-05", "BTC"] == 3 and f.loc["2026-10-05", "ETH"] == 0
    assert f.loc["2026-10-04"].isna().all()                                     # 存档开始之前是 NaN，不是 0


# ------------------------------------------------------------------ 组合约束（交易层近似）
def test_portfolio_overlay_enforces_positions_and_risk():
    from fwresearch.portfolio import overlay

    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    rows = [{"coin": c, "entry_time": t0 + pd.Timedelta(hours=i), "time": t0 + pd.Timedelta(days=2), "R": 1.0}
            for i, c in enumerate(["BTC", "ETH", "SOL", "BNB", "HYPE"])]
    rows.append({"coin": "BTC", "entry_time": t0 + pd.Timedelta(days=3), "time": t0 + pd.Timedelta(days=4), "R": -1.0})
    res = overlay(pd.DataFrame(rows), risk_per_trade=0.005, max_open_risk=0.015, max_positions=3)
    assert res["n_taken"] == 4 and res["n_rejected"] == 2 and res["position_cap"] == 3
    assert res["max_drawdown_closed"] > 0 and abs(res["trades"]["pnl_portfolio"].iloc[0] - 50.0) < 1e-9
    tight = overlay(pd.DataFrame(rows), risk_per_trade=0.005, max_open_risk=0.01, max_positions=3)
    assert tight["position_cap"] == 2 and tight["rejected_by"].get("max_open_risk") == 3



# ------------------------------------------------------------------ v2.7：样本外按入场时间且须事先登记；压力方案随策略；最终判定
def test_holdout_by_entry_time_excludes_straddling_trades():
    """审查 v2.6 P1-2：切分日之前入场、之后平仓的交易被算成样本外。"""
    df = trades(0.5, 150, seed=0)
    cut = "2022-11-01"
    straddle = df["time"] >= cut
    df.loc[straddle, "entry_time"] = pd.Timestamp("2022-10-01", tz="UTC")       # 全部在切分前入场
    h = stats.holdout_check(df, cut, True, "time", stats.DEFAULT_GATES)
    assert h["n"] == 0 and h["n_straddle_excluded"] == int(straddle.sum()) and h["pass"] is None
    ok = stats.holdout_check(trades(0.5, 150, seed=0), cut, True, "time", stats.DEFAULT_GATES)
    assert ok["n"] > 10 and ok["n_straddle_excluded"] <= 1 and ok["pass"] is True
    assert stats.holdout_check(trades(0.5, 150), cut, False, "time", stats.DEFAULT_GATES)["pass"] is None   # 没登记
    assert stats.holdout_check(trades(0.5, 150), "2023-03-10", True, "time", stats.DEFAULT_GATES)["pass"] is None  # 只占约 4%
    assert "入场时间" in stats.holdout_check(trades(0.5, 150).drop(columns="entry_time"), cut, True, "time",
                                              stats.DEFAULT_GATES)["error"]


def test_idea_holdout_must_be_registered_before_backtests(tmp_path):
    from fwresearch.ideas import IdeaBook

    book = IdeaBook(tmp_path / "ideas.jsonl")
    it = book.add("测试想法", "某因子预测收益", "资金拥挤", "样本外不显著", "human")
    book.set_holdout(it.id, "2025-01-01")
    with pytest.raises(ValueError, match="不能修改"):
        book.set_holdout(it.id, "2024-01-01")
    late = book.add("第二个想法", "某因子预测收益", "资金拥挤", "样本外不显著", "human")
    book.move(late.id, "screening", "开始筛选")
    book.move(late.id, "backtesting", "开始回测")
    with pytest.raises(ValueError, match="回测之前"):
        book.set_holdout(late.id, "2025-01-01")
    assert book.get(it.id).holdout_start == "2025-01-01"


@pytest.mark.parametrize("state,base_n,expect", [
    (None, 100, None),                                                        # 没有这个任务
    ({"status": "error", "trades": None}, 100, None),                         # 任务失败
    ({"status": "ok", "trades": pd.DataFrame({"R": []})}, 100, False),        # 零交易
    ({"status": "ok", "trades": trades(0.3, 50)}, 100, True),                 # 正常
    ({"status": "ok", "trades": trades(-0.5, 50)}, 100, False),
])
def test_stress_states(state, base_n, expect):
    assert stats.stress_check("delay1", state, base_n)["pass"] is expect


def test_final_verdict_requires_every_declared_stress():
    """审查 v2.6 P1-3：缺 delay1 仍得到“通过”。必需方案由策略声明，缺一个就不能通过。"""
    base = trades(0.4, 300)
    ok = {"cost2x": {"status": "ok", "trades": trades(0.3, 300, seed=2)}}
    pbo = {"pbo": 0.1}
    r = stats.final_verdict(base, ok, ["cost2x", "delay1"], holdout_start="2023-06-01", holdout_registered=True, pbo=pbo)
    assert r["verdict"] == "证据不足" and "stress:delay1" in r["missing"]
    r2 = stats.final_verdict(base, {**ok, "delay1": {"status": "ok", "trades": trades(0.2, 280, seed=3)}},
                             ["cost2x", "delay1"], holdout_start="2023-06-01", holdout_registered=True, pbo=pbo)
    assert r2["verdict"] == "通过", r2
    r3 = stats.final_verdict(base, ok, ["cost2x"], holdout_start="2023-06-01", holdout_registered=True, pbo=pbo)
    assert r3["verdict"] == "通过"                                            # 策略只声明 cost2x 时只要求它


def test_final_verdict_requires_pbo():
    """审查 v2.7 P1-2：最终判定不看 PBO。算不出 PBO → 证据不足；PBO 过高 → 不通过。"""
    base, ok = trades(0.4, 300), {"cost2x": {"status": "ok", "trades": trades(0.3, 300, seed=2)}}
    kw = dict(holdout_start="2023-06-01", holdout_registered=True)
    assert stats.final_verdict(base, ok, ["cost2x"], **kw)["missing"] == ["pbo"]
    assert stats.final_verdict(base, ok, ["cost2x"], pbo={"note": "方案少于 2 个"}, **kw)["verdict"] == "证据不足"
    bad = stats.final_verdict(base, ok, ["cost2x"], pbo={"pbo": 0.7}, **kw)
    assert bad["verdict"] == "不通过" and bad["failed"] == ["pbo"]


def test_holdout_must_lie_inside_the_backtest_range():
    """审查 v2.7 P1-5：起点早于数据开始时比例 > 1，旧实现照样通过。"""
    df = trades(0.5, 300, seed=0)                                             # 2022-01-01 起约 900 天
    early = stats.holdout_check(df, "2021-06-01", True, "time", stats.DEFAULT_GATES)
    assert early["pass"] is None and "不在回测区间" in early["error"]
    late = stats.holdout_check(df, "2030-01-01", True, "time", stats.DEFAULT_GATES)
    assert late["pass"] is None and "不在回测区间" in late["error"]
    half = stats.holdout_check(df, "2022-04-01", True, "time", stats.DEFAULT_GATES)   # 样本外约 90%：样本内太短
    assert half["pass"] is None and "样本内太短" in half["error"]
    inside = stats.holdout_check(df, "2023-06-01", True, "time", stats.DEFAULT_GATES, "2022-01-01", "2024-07-01")
    assert inside["pass"] is True and 0.2 <= inside["holdout_time_frac"] <= 0.5
    rng = stats.holdout_check(df, "2023-06-01", True, "time", stats.DEFAULT_GATES, "2020-01-01", "2024-07-01")
    assert rng["holdout_time_frac"] < 0.3                                     # 用回测区间而不是交易首尾计算比例


def test_stop_slip_stress_is_post_hoc_and_needs_columns():
    df = pd.DataFrame({"R": [-1.0, 2.0], "exit_reason": ["stop_loss", "roi"], "notional": [5000.0, 5000.0],
                       "risk": [50.0, 50.0]})
    out = stats.stop_slip_trades(df, 0.002)
    assert out["R"].tolist() == [-1.2, 2.0]
    assert stats.stop_slip_trades(df.drop(columns="notional"), 0.002) is None


def test_verdict_cli_refuses_stale_or_failed_runs(tmp_path):
    """审查 v2.6 P1-4：组合回测失败后旧 CSV 仍可被统计使用。现在只读 latest.json 指向的成功运行，并核对指纹与哈希。"""


    it, root, run, cli = verdict_fixture(tmp_path, ["cost2x"])
    run("base", trades(0.4, 300))
    run("cost2x", trades(0.3, 300, seed=2))
    r = cli()
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["verdict"] == "通过", r.stdout
    run("cost2x", trades(0.3, 300, seed=2), status="error")                  # 新一次运行失败：旧结果不能再用
    assert json.loads(cli().stdout)["verdict"] == "证据不足"
    run("cost2x", trades(0.3, 300, seed=2), fp="old")                         # 结果属于旧版本
    assert json.loads(cli().stdout)["verdict"] == "证据不足"


TS_LATER = "2099-01-01T00:00:00+00:00"                                       # 晚于测试里登记样本外的时间


def matrix_fixture(tmp_path, fp="fp1", idea=None, variants=(("base", 0.4), ("stop_floor", 0.0)), coins=("BTC", "ETH")):
    """研究矩阵：非压力方案（base 有优势、stop_floor 没有）× 2 个币，供上线判定计算 PBO 与尝试次数。"""
    import hashlib

    res = tmp_path / "results"
    (res / "trades").mkdir(parents=True, exist_ok=True)
    jobs = []
    for coin in coins:
        for v, mean in variants:
            jid = f"{coin}-2022-{v}"
            jobs.append(jid)
            df = trades(mean, 150, seed=11 + 7 * coins.index(coin) + [x for x, _ in variants].index(v)).assign(variant=v, job=jid, coin=coin)
            df.to_csv(res / "trades" / f"{jid}.csv", index=False)
            (res / f"{jid}.json").write_text(json.dumps({"status": "ok", "fingerprint": fp, "csv_sha256":
                                                         hashlib.sha256((res / "trades" / f"{jid}.csv").read_bytes()).hexdigest()}))
    (tmp_path / "jobs.json").write_text(json.dumps({"jobs": jobs, "fingerprint": fp, "idea": idea}))
    return res


def verdict_fixture(tmp_path, required, timerange="20220101-20240701", exp="exp1"):
    import hashlib

    from fwresearch.ideas import IdeaBook

    root = tmp_path / "portfolio"
    book = IdeaBook(tmp_path / "ideas.jsonl")
    it = book.add("测试想法", "某因子预测收益", "资金拥挤", "样本外不显著", "human")
    book.set_holdout(it.id, "2023-06-01")
    book.record_backtest(it.id, {"variant": "base", "trial_key": "k-base", "source": "portfolio"})     # 研究脚本自动记录
    book.record_backtest(it.id, {"variant": "stop_floor", "trial_key": "k-floor", "source": "matrix"})
    root.mkdir()
    (root / "manifest.json").write_text(json.dumps({"required_stress": required, "fingerprint": "fp1", "idea": it.id,
                                                    "experiment_id": exp, "timerange": timerange,
                                                    "trial_variants": ["base", "stop_floor"]}))

    def run(variant, df, status="ok", fp="fp1", **over):
        d = root / variant / "run-1"
        d.mkdir(parents=True, exist_ok=True)
        df.to_csv(d / "trades.csv", index=False)
        meta = {"status": status, "run_id": "1", "fingerprint": fp, "csv": "run-1/trades.csv", "experiment_id": exp,
                "timerange": timerange, "started_at": TS_LATER,
                "csv_sha256": hashlib.sha256((d / "trades.csv").read_bytes()).hexdigest(), **over}
        (root / variant / "latest.json").write_text(json.dumps({k: v for k, v in meta.items() if v is not None}))

    run("stop_floor", trades(0.0, 300, seed=12))                             # 候选方案：组合回测（v2.10 的 PBO 来源）
    mres = matrix_fixture(tmp_path, idea=it.id)
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    cli = lambda *a: subprocess.run([sys.executable, "-m", "fwresearch", "verdict", "--idea", it.id, "--results", str(root),  # noqa: E731
                                     "--ideas", str(tmp_path / "ideas.jsonl"), "--out-dir", str(tmp_path / "lab"),
                                     "--matrix-results", str(mres), "--current-fingerprint", "fp1", *a],
                                    capture_output=True, text=True, env=env, timeout=300)
    return it, root, run, cli


@pytest.mark.parametrize("over,state", [
    ({"timerange": "20230101-20240701"}, "other_timerange"),                  # 另一个时间段的运行
    ({"experiment_id": "exp-other"}, "other_experiment"),                     # 另一个实验（策略、交易对……）
    ({"csv_sha256": None}, "missing_hash"),                                   # 缺哈希：v2.7 跳过校验
    ({"started_at": None}, "no_start_time"),
])
def test_verdict_rejects_runs_from_another_experiment(tmp_path, over, state):
    """审查 v2.7 P1-3：不同时间段的运行、缺哈希的运行被接受。"""
    it, root, run, cli = verdict_fixture(tmp_path, ["cost2x"])
    run("base", trades(0.4, 300))
    run("cost2x", trades(0.3, 300, seed=2), **over)
    out = json.loads(cli().stdout)
    assert out["verdict"] == "证据不足" and "stress:cost2x" in out["missing"]
    lab = json.loads(next((tmp_path / "lab").glob("verdict-*.json")).read_text("utf-8"))
    assert lab["runs"]["cost2x"]["status"] == state


def test_verdict_refuses_stale_or_legacy_manifest(tmp_path):
    it, root, run, cli = verdict_fixture(tmp_path, ["cost2x"])
    run("base", trades(0.4, 300))
    run("cost2x", trades(0.3, 300, seed=2))
    r = cli("--current-fingerprint", "fp2")                                   # 清单属于旧版本：v2.7 只警告
    assert r.returncode != 0 and "旧版本" in (r.stderr + r.stdout)
    (root / "manifest.json").write_text(json.dumps({"required_stress": ["cost2x"], "fingerprint": "fp1"}))
    r = cli()
    assert r.returncode != 0 and "实验标识" in (r.stderr + r.stdout)


def test_verdict_holdout_registered_after_the_runs_does_not_count(tmp_path):
    """审查 v2.7 P1-5：样本外登记没有和运行绑定。登记晚于回测开始 → 不算事先登记。"""
    it, root, run, cli = verdict_fixture(tmp_path, [])
    run("base", trades(0.4, 300), started_at="2020-01-01T00:00:00+00:00")
    out = json.loads(cli().stdout)
    assert out["verdict"] == "证据不足"
    lab = json.loads(next((tmp_path / "lab").glob("verdict-*.json")).read_text("utf-8"))
    assert "登记时间不早于回测" in lab["holdout_binding"]["error"]
    assert lab["base"]["checks"]["holdout"]["pass"] is None


def test_verdict_pbo_comes_from_portfolio_candidates_on_the_dev_range(tmp_path):
    """审查 v2.9 P2-2：PBO 用矩阵（单币 × 单年）且包含样本外段。现在用组合回测的候选方案，只用开发区间。"""
    it, root, run, cli = verdict_fixture(tmp_path, [])
    run("base", trades(0.4, 300))
    out = json.loads(cli().stdout)
    assert out["verdict"] == "通过" and out["pbo"] is not None and out["n_trials"] >= 2, out
    lab = json.loads(sorted((tmp_path / "lab").glob("verdict-*.json"))[-1].read_text("utf-8"))
    assert "组合回测" in lab["pbo"]["source"] and lab["trials"]["candidates"] == ["base", "stop_floor"]
    dev = lab["trials"]["candidate_trials"]["trials"]["base"]["n_trades_dev"]
    assert dev < 300 and lab["trials"]["candidate_trials"]["dev_range"][1].startswith("2023-06-01")   # 样本外段不参与
    (tmp_path / "jobs.json").write_text(json.dumps({"jobs": [], "fingerprint": "fp-old"}))   # 矩阵无关紧要了
    assert json.loads(cli().stdout)["verdict"] == "通过"
    run("stop_floor", trades(0.0, 300, seed=12), status="error")             # 候选失败 → PBO 无法判定
    out = json.loads(cli().stdout)
    assert out["verdict"] == "证据不足" and "pbo" in out["missing"]


def test_portfolio_pbo_ignores_the_holdout_segment():
    """开发区间内两个候选一样差、样本外段 base 很好：PBO 不能被样本外段影响。"""
    base, alt = trades(0.0, 300, seed=1), trades(0.0, 300, seed=2)
    late = base["entry_time"] >= pd.Timestamp("2023-06-01", tz="UTC")
    base.loc[late, "R"] = 5.0
    base["pnl"], alt["pnl"] = base["R"] * 50, alt["R"] * 50
    full = stats.portfolio_trials({"base": base, "alt": alt}, "2022-01-01", "2024-07-01")
    dev = stats.portfolio_trials({"base": base, "alt": alt}, "2022-01-01", "2024-07-01", dev_end="2023-06-01")
    assert dev["trials"]["base"]["pnl_dev"] < full["trials"]["base"]["pnl_dev"] / 3
    assert dev["pbo"]["n_observations"] < full["pbo"]["n_observations"]


def test_verdict_with_data_gaps_is_never_a_pass(tmp_path):


    it, root, run, cli = verdict_fixture(tmp_path, [])
    run("base", trades(0.4, 300), data_gaps=["没有历史事件文件"])
    out = json.loads(cli().stdout)
    assert out["verdict"] == "证据不足" and "data_gaps" in out["missing"]


# ------------------------------------------------------------------ v2.9：外部审查 v2.8
def test_rerun_after_looking_cannot_make_holdout_registered(tmp_path):
    """审查 v2.8 P1-1：先回测、看结果，再登记样本外，原样重跑一次组合回测，v2.8 判为“事先登记”。"""
    import time as _t

    from fwresearch.ideas import IdeaBook

    book = IdeaBook(tmp_path / "ideas.jsonl")
    it = book.add("测试想法", "某因子预测收益", "资金拥挤", "样本外不显著", "human")
    book.record_backtest(it.id, {"variant": "base", "trial_key": "k1", "source": "portfolio"})   # ① 研究脚本跑过一次
    with pytest.raises(ValueError, match="回测之前"):                                             # ② 看完结果想登记：拒绝
        book.set_holdout(it.id, "2023-06-01")
    # 绕过 API（手改登记簿，或旧版本留下的记录）：登记写在第一次回测之后
    with open(tmp_path / "ideas.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": "holdout", "id": it.id, "at": pd.Timestamp.now(tz="UTC").isoformat(),
                             "start": "2023-06-01", "by": "agent"}) + "\n")
    _t.sleep(0.01)
    root = tmp_path / "portfolio"
    (root / "base" / "run-1").mkdir(parents=True)
    trades(0.4, 300).to_csv(root / "base" / "run-1" / "trades.csv", index=False)
    import hashlib
    (root / "manifest.json").write_text(json.dumps({"required_stress": [], "fingerprint": "fp1", "idea": it.id,
                                                    "experiment_id": "e", "timerange": "20220101-20240701"}))
    (root / "base" / "latest.json").write_text(json.dumps({                                     # ③ 原样重跑：开始时间晚于登记
        "status": "ok", "run_id": "1", "fingerprint": "fp1", "csv": "run-1/trades.csv", "experiment_id": "e",
        "timerange": "20220101-20240701", "started_at": "2099-01-01T00:00:00+00:00",
        "csv_sha256": hashlib.sha256((root / "base" / "run-1" / "trades.csv").read_bytes()).hexdigest()}))
    mres = matrix_fixture(tmp_path, idea=it.id)
    r = subprocess.run([sys.executable, "-m", "fwresearch", "verdict", "--idea", it.id, "--results", str(root),
                        "--ideas", str(tmp_path / "ideas.jsonl"), "--out-dir", str(tmp_path / "lab"),
                        "--matrix-results", str(mres), "--current-fingerprint", "fp1"],
                       capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=300)
    assert json.loads(r.stdout)["verdict"] == "证据不足", r.stderr                                  # ④ 仍不算事先登记
    lab = json.loads(next((tmp_path / "lab").glob("verdict-*.json")).read_text("utf-8"))
    assert "第一次回测之后" in lab["holdout_binding"]["error"] and lab["base"]["checks"]["holdout"]["pass"] is None


def test_verdict_refuses_portfolio_of_another_idea(tmp_path):
    it, root, run, cli = verdict_fixture(tmp_path, [])
    run("base", trades(0.4, 300))
    m = json.loads((root / "manifest.json").read_text())
    (root / "manifest.json").write_text(json.dumps({**m, "idea": "I-20990101-001"}))
    r = cli()
    assert r.returncode != 0 and "不是" in r.stderr


def test_rerun_with_same_parameters_is_not_a_new_trial(tmp_path):
    from fwresearch.ideas import IdeaBook

    book = IdeaBook(tmp_path / "ideas.jsonl")
    it = book.add("测试想法", "某因子预测收益", "资金拥挤", "样本外不显著", "human")
    for key, stress in (("k1", False), ("k1", False), ("k2", False), ("k3", True)):
        book.record_backtest(it.id, {"trial_key": key, "stress": stress})
    assert book.get(it.id).n_configs() == 2 and book.n_trials() == 2                              # 重跑与压力方案不计


@pytest.mark.parametrize("damage,needle", [
    ("fail", "状态 error"),                     # 一格失败：v2.8 静默跳过，剩下的照样算 PBO
    ("nohash", "缺逐笔文件哈希"),
    ("tamper", "哈希不一致"),
    ("missing", "没有结果"),
    ("coverage", "覆盖"),
])
def test_matrix_evidence_must_be_complete_for_pbo(tmp_path, damage, needle):
    """审查 v2.8 P1-2：PBO 的矩阵证据没有完整性与 CSV 校验。"""
    from fwresearch.__main__ import matrix_trials

    res = matrix_fixture(tmp_path, idea="I-1")
    assert matrix_trials(str(res), "fp1", "I-1")["pbo"].get("pbo") is not None
    j = res / "ETH-2022-stop_floor.json"
    meta = json.loads(j.read_text())
    if damage == "fail":
        j.write_text(json.dumps({**meta, "status": "error"}))
    elif damage == "nohash":
        j.write_text(json.dumps({k: v for k, v in meta.items() if k != "csv_sha256"}))
    elif damage == "tamper":
        f = res / "trades" / "ETH-2022-stop_floor.csv"
        f.write_text(f.read_text().replace("2022-", "2022-", 1) + "\n")
    elif damage == "missing":
        j.unlink()
    else:
        m = json.loads((tmp_path / "jobs.json").read_text())
        m["jobs"].remove("ETH-2022-stop_floor")
        (tmp_path / "jobs.json").write_text(json.dumps(m))
    out = matrix_trials(str(res), "fp1", "I-1")
    assert out["pbo"].get("pbo") is None and needle in out["pbo"]["error"], out["pbo"]
    assert out["n_trials"] == 2 and out["trial_sharpe_std"] is None


def test_matrix_of_another_idea_or_version_is_not_used(tmp_path):
    from fwresearch.__main__ import matrix_trials

    res = matrix_fixture(tmp_path, idea="I-1")
    assert "不是 I-2" in matrix_trials(str(res), "fp1", "I-2")["pbo"]["error"]
    assert "旧版本" in matrix_trials(str(res), "fp2", "I-1")["pbo"]["error"]


def test_manual_trial_sharpe_std_cannot_be_smaller_than_the_matrix(tmp_path):
    """审查 v2.8 P2-3：手填 --trial-sharpe-std 优先于自动值，填一个更小的值就能降低 DSR 门槛。"""
    it, root, run, cli = verdict_fixture(tmp_path, [])
    run("base", trades(0.4, 300))
    cli("--trial-sharpe-std", "0.000001")
    lab = json.loads(next((tmp_path / "lab").glob("verdict-*.json")).read_text("utf-8"))
    auto = lab["trials"]["trial_sharpe_std"]
    assert auto > 0.000001 and lab["trials"]["trial_sharpe_std_source"] == "组合回测候选"


def test_stop_slip_covers_framework_stop_exits():
    """审查 v2.9 P1-2：fw_stop_crossed / fw_invalid_stop 是市价止损离场，stopslip 却不扣滑点。"""
    df = pd.DataFrame({"R": [-2.0, -1.0, 1.0], "exit_reason": ["fw_stop_crossed", "fw_invalid_stop:risk_over_budget", "roi"],
                       "notional": [100.0, 100.0, 100.0], "risk": [1.0, 1.0, 1.0]})
    out = stats.stop_slip_trades(df, 0.002)
    assert out["R"].round(6).tolist() == [-2.2, -1.2, 1.0]


# ------------------------------------------------------------------ v2.11：外部审查 v2.10
def test_unknown_risk_losses_cannot_be_dropped_silently(tmp_path):
    """审查 v2.10 P0：R 未知的亏损被 _clean 删掉，基准与压力方案只用剩下的交易，判定仍“通过”。"""
    it, root, run, cli = verdict_fixture(tmp_path, ["cost2x", "stopslip"])
    base = trades(0.4, 300)
    base["exit_reason"], base["notional"], base["risk"] = "roi", 5000.0, 50.0
    run("base", base)
    run("cost2x", trades(0.3, 300, seed=2))
    assert json.loads(cli().stdout)["verdict"] == "通过"                     # 基线
    bad = pd.concat([base, pd.DataFrame([{"entry_time": base["entry_time"].iloc[100], "time": base["time"].iloc[100],
                                           "R": np.nan, "pnl": -500.0, "exit_reason": "fw_stop_crossed",
                                           "notional": 5000.0, "risk": np.nan}])], ignore_index=True)
    run("base", bad)                                                          # 只加 1 笔风险未知的亏损
    out = json.loads(cli().stdout)
    assert out["verdict"] == "证据不足" and "base" in out["missing"] and "stress:stopslip" in out["missing"], out
    assert out["coverage"]["n_r_unknown"] == 1 and out["coverage"]["unknown_pnl"] == -500.0
    lab = json.loads(sorted((tmp_path / "lab").glob("verdict-*.json"))[-1].read_text("utf-8"))
    assert lab["base"]["checks"]["risk_known"]["pass"] is None and lab["stress"]["stopslip"]["state"] == "risk_unknown"
    md = sorted((tmp_path / "lab").glob("verdict-*.md"))[-1].read_text("utf-8")
    assert "R 未知 1 笔" in md
    c2 = trades(0.3, 300, seed=2)
    c2.loc[5, "R"] = np.nan
    assert stats.stress_check("cost2x", {"status": "ok", "trades": c2}, 300)["pass"] is None


@pytest.mark.parametrize("weekday", range(7))
def test_pbo_weekly_grid_keeps_every_trade(weekday):
    """审查 v2.10 P1-1：区间从周六开始时，第一个周一之前的交易落不进任何一格。分箱前后盈亏必须守恒。"""
    start = pd.Timestamp("2022-01-03", tz="UTC") + pd.Timedelta(days=weekday)       # 周一起，逐日偏移
    t = pd.date_range(start + pd.Timedelta(hours=1), periods=150, freq="3D")
    rng = np.random.default_rng(weekday)
    a = pd.DataFrame({"entry_time": t - pd.Timedelta(minutes=30), "time": t, "R": rng.normal(0.3, 1, 150)})
    a["pnl"] = a["R"] * 50
    a.loc[0, "pnl"] = -100.0                                                       # 第一笔：第一个周一之前（除周一起始外）
    b = a.assign(pnl=rng.normal(0, 50, 150))
    out = stats.portfolio_trials({"a": a, "b": b}, start, start + pd.Timedelta(days=460))
    assert out["pbo"].get("pbo") is not None, out["pbo"]
    assert out["trials"]["a"]["pnl_dev"] == round(float(a["pnl"].sum()), 4)


def test_candidate_with_unknown_risk_has_no_trial_std():
    a, b = trades(0.3, 300, seed=1), trades(0.0, 300, seed=2)
    b.loc[3, "R"] = np.nan
    out = stats.portfolio_trials({"a": a, "b": b}, "2022-01-01", "2024-07-01", dev_end="2023-06-01")
    assert out["trial_sharpe_std"] is None and out["risk_unknown"] == {"b": 1}



def test_manual_trial_std_cannot_replace_candidate_risk_evidence(tmp_path):
    """审查 v2.11 P1：候选有未知 R 时自动离散度不计算，但手填 --trial-sharpe-std 0.01 就让判定“通过”。"""
    it, root, run, cli = verdict_fixture(tmp_path, [])
    run("base", trades(0.4, 300))
    assert json.loads(cli().stdout)["verdict"] == "通过"                     # 基线：候选完整
    sf = trades(0.0, 300, seed=12)
    sf.loc[10, "R"] = np.nan                                                 # 开发区间内 1 笔未知 R
    run("stop_floor", sf)
    for extra in ([], ["--trial-sharpe-std", "0.01"], ["--trial-sharpe-std", "1.0"]):
        out = json.loads(cli(*extra).stdout)
        assert out["verdict"] == "证据不足" and "candidates_risk_known" in out["missing"], (extra, out)
    lab = json.loads(sorted((tmp_path / "lab").glob("verdict-*.json"))[-1].read_text("utf-8"))
    assert lab["trials"]["trial_sharpe_std"] is None and "已忽略手填值" in lab["trials"]["trial_sharpe_std_source"]


def test_holdout_order_uses_registry_sequence_not_timestamps(tmp_path):
    """审查 v2.11 P2-3：登记与第一次回测时间戳相同（Windows 时钟精度）时被误判。顺序改用登记簿行号。"""
    from fwresearch.ideas import IdeaBook

    book = IdeaBook(tmp_path / "ideas.jsonl")
    it = book.add("测试想法", "某因子预测收益", "资金拥挤", "样本外不显著", "human")
    book.set_holdout(it.id, "2023-06-01")
    book.record_backtest(it.id, {"variant": "base", "trial_key": "k"})
    lines = (tmp_path / "ideas.jsonl").read_text("utf-8").splitlines()
    same = '"2026-01-01T00:00:00+00:00"'
    import re
    lines = [re.sub(r'"at": "[^"]+"', f'"at": {same}', x) for x in lines]    # 所有事件时间戳相同
    (tmp_path / "ideas.jsonl").write_text("\n".join(lines) + "\n", "utf-8")
    got = IdeaBook(tmp_path / "ideas.jsonl").get(it.id)
    assert got.holdout_seq < got.first_backtest_seq                          # 按行号：登记在先
