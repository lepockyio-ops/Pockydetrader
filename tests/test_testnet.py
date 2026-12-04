"""交易所官方模拟盘（v2.16）：Binance Demo Trading / Hyperliquid testnet 的配置、凭据文件、运行时守卫。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import ccxt
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))
import fw_assets as A  # noqa: E402
import fw_venue as V  # noqa: E402
from s03ft import cli, testnet  # noqa: E402
from test_framework_guarantees import NOW, strat, tag  # noqa: E402

T = "https://api.hyperliquid-testnet.xyz"
ADDR = "0x" + "ab" * 20
PK = "0x" + "cd" * 32


def binance(demo=True):
    b = ccxt.binance({"options": {"defaultType": "future"}})
    if demo:
        b.enable_demo_trading(True)
    return b


def hyper(sandbox=True, urls=True):
    cfg = {}
    if sandbox:
        cfg["options"] = {"sandboxMode": True}
    if urls:
        cfg["urls"] = {"api": {"public": T, "private": T, "ws": {"public": "wss://api.hyperliquid-testnet.xyz/ws"}}}
    return ccxt.hyperliquid(cfg)


@pytest.mark.parametrize("name,api,ws,ok", [
    ("binance", binance(), False, True),
    ("binance", binance(False), False, False),          # 生产环境
    ("binance", binance(), True, False),                # 启用了 WebSocket
    ("hyperliquid", hyper(), False, True),
    ("hyperliquid", hyper(sandbox=False), False, False),   # 地址是测试网，但按主网签名
    ("hyperliquid", hyper(urls=False), False, False),      # sandboxMode 打开但地址还是主网
    ("hyperliquid", ccxt.hyperliquid(), False, False),
    ("okx", ccxt.okx(), False, False),                  # 不支持的交易所
])
def test_venue_problems_on_real_ccxt_objects(name, api, ws, ok):
    assert (V.venue_problems(name, [api], ws) == []) is ok


def test_ccxt_set_sandbox_mode_also_passes():
    h = ccxt.hyperliquid()
    h.set_sandbox_mode(True)
    assert V.venue_problems("hyperliquid", [h], False) == []


def fake_dp(s, api, ws=False, runmode="dry_run"):
    s.dp._exchange = SimpleNamespace(_api=api, _api_async=None, _exchange_ws=object() if ws else None)
    s.dp.runmode = SimpleNamespace(value=runmode)
    return s


def test_framework_guard_blocks_start_and_entries():
    cfg = {"fw_testnet_only": True, "exchange": {"name": "binance"}}
    ok = fake_dp(strat(config=cfg), binance())
    ok.bot_start()
    assert ok.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, tag(98.0), "long")
    bad = fake_dp(strat(config=cfg), binance(False))
    with pytest.raises(ValueError, match="fw_testnet_only"):
        bad.bot_start()
    assert not bad.confirm_trade_entry("BTC/USDT:USDT", "limit", 1, 100.0, "GTC", NOW, tag(98.0), "long")
    nodp = strat(config=cfg)                                         # 拿不到交易所对象：拒绝
    with pytest.raises(ValueError, match="拿不到"):
        nodp.bot_start()
    bt = fake_dp(strat(config=cfg), binance(False), runmode="backtest")   # 回测不下单，不检查
    bt.bot_start()
    plain = fake_dp(strat(config={"exchange": {"name": "binance"}}), binance(False))   # 没标 fw_testnet_only：不受影响
    plain.bot_start()


@pytest.mark.parametrize("e", testnet.EXCHANGES)
def test_testnet_configs(e):
    cf = testnet.config_path(ROOT, e)
    c = json.loads(cf.read_text("utf-8"))
    assert c["dry_run"] is False and c["fw_testnet_only"] is True and "fw_sim_only" not in c
    out = []
    testnet.config_checks(lambda n, ok, d="": out.append((n, ok, d)), cf, ROOT)
    assert all(ok for _, ok, _ in out), out
    from freqtrade.configuration.config_validation import validate_config_schema

    validate_config_schema(c)
    # v2.18：全市场动态列表（模拟盘的成交量没有意义，不按成交量过滤）；股票合约自动归到 us_equity
    assert c["exchange"]["pair_whitelist"] == [] and c["pairlists"][0]["method"] == "VolumePairList"
    assert "min_value" not in c["pairlists"][0]
    cls = c["fw_asset_classes"]["us_equity"]
    assert cls["pairs"] == [] and cls["auto_tradfi"] is True
    assert c["exchange"]["pair_blacklist"] == A.blacklist_patterns(prefixes=("XYZ-",) if e == "hyperliquid" else ("",))
    assert c["exchange"]["enable_ws"] is False and f"testnet-{e}" in c["db_url"]


def test_config_checks_catch_keys_and_mainnet(tmp_path):
    c = json.loads(testnet.config_path(ROOT, "hyperliquid").read_text("utf-8"))
    c["exchange"]["privateKey"] = PK
    c["exchange"]["ccxt_config"]["urls"]["api"]["private"] = "https://api.hyperliquid.xyz"
    f = tmp_path / "c.json"
    f.write_text(json.dumps(c), "utf-8")
    out = {}
    testnet.config_checks(lambda n, ok, d="": out.__setitem__(n, ok), f, ROOT)
    assert [ok for n, ok in out.items() if "凭据" in n] == [False]
    assert [ok for n, ok in out.items() if "按配置只连" in n] == [False]


def env_file(tmp_path, text, mode=0o600):
    f = tmp_path / "t.env"
    f.write_text(text, "utf-8")
    os.chmod(f, mode)
    return f


def test_env_file_rules(tmp_path):
    good = env_file(tmp_path, f"# c\nFREQTRADE__EXCHANGE__WALLET_ADDRESS={ADDR}\nexport FREQTRADE__EXCHANGE__PRIVATE_KEY='{PK}'\n")
    v, p = testnet.read_env_file(good, "hyperliquid")
    assert p == [] and v["FREQTRADE__EXCHANGE__PRIVATE_KEY"] == PK
    _, p = testnet.read_env_file(env_file(tmp_path, good.read_text(), 0o644), "hyperliquid")
    assert any("chmod 600" in x for x in p)
    _, p = testnet.read_env_file(env_file(tmp_path, good.read_text() + "FREQTRADE__DRY_RUN=false\n"), "hyperliquid")
    assert any("不允许" in x for x in p)                                # 不能借环境变量改别的配置
    _, p = testnet.read_env_file(env_file(tmp_path, "FREQTRADE__EXCHANGE__WALLET_ADDRESS=0x12\nFREQTRADE__EXCHANGE__PRIVATE_KEY=zz\n"), "hyperliquid")
    assert len(p) == 2 and not any("0x12" in x or "zz" in x for x in p)    # 问题里不出现值
    _, p = testnet.read_env_file(env_file(tmp_path, "FREQTRADE__EXCHANGE__KEY=abc\n"), "binance")
    assert any("SECRET" in x for x in p) and not any("abc" in x for x in p)
    _, p = testnet.read_env_file(tmp_path / "none.env", "binance")
    assert "不存在" in p[0]


def run_cli(argv, monkeypatch):
    calls = []
    monkeypatch.setattr(testnet.subprocess, "run", lambda cmd, cwd=None, env=None: calls.append((cmd, env)) or SimpleNamespace(returncode=0))
    monkeypatch.delenv("S03_FT_EXTRA_CONFIG", raising=False)
    return cli.main(argv), calls


def test_run_uses_only_env_file_credentials(tmp_path, monkeypatch, capsys):
    f = env_file(tmp_path, f"FREQTRADE__EXCHANGE__WALLET_ADDRESS={ADDR}\nFREQTRADE__EXCHANGE__PRIVATE_KEY={PK}\n")
    monkeypatch.setenv("FREQTRADE__EXCHANGE__NAME", "okx")                        # 外部环境变量不能改配置
    monkeypatch.setenv("FREQTRADE__DRY_RUN", "false")
    rc, calls = run_cli(["testnet", "run", "--exchange", "hyperliquid", "--env-file", str(f), "--strategy", "X"], monkeypatch)
    assert rc == 0 and len(calls) == 1
    cmd, env = calls[0]
    assert cmd[:4] == ["freqtrade", "trade", "-c", str(testnet.config_path(ROOT, "hyperliquid"))] and "X" in cmd
    assert {k for k in env if k.startswith("FREQTRADE__")} == set(testnet.ENV_VARS["hyperliquid"])
    out = capsys.readouterr()
    assert PK not in out.out + out.err and ADDR not in out.out + out.err


def test_run_refuses_when_checks_fail(tmp_path, monkeypatch):
    f = env_file(tmp_path, f"FREQTRADE__EXCHANGE__WALLET_ADDRESS={ADDR}\nFREQTRADE__EXCHANGE__PRIVATE_KEY={PK}\n", 0o644)
    rc, calls = run_cli(["testnet", "run", "--exchange", "hyperliquid", "--env-file", str(f)], monkeypatch)
    assert rc == 2 and calls == []
    rc, calls = run_cli(["testnet", "check", "--exchange", "binance", "--env-file", str(tmp_path / "x.env")], monkeypatch)
    assert rc != 0 and calls == []


def _reachable(url):
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=b'{"type":"meta"}', headers={"Content-Type": "application/json"}), timeout=10)
        return True
    except Exception:                                         # noqa: BLE001
        return False


@pytest.mark.skipif(not _reachable(T + "/info"), reason="需要能访问 Hyperliquid 测试网")
def test_real_freqtrade_refuses_mainnet_override(tmp_path):
    """真实 freqtrade 启动：官方模拟盘配置被附加配置改成主网地址时，框架守卫让机器人拒绝启动（不需要凭据：用 dry_run 启动）。"""
    over = tmp_path / "o.json"
    over.write_text(json.dumps({"dry_run": True, "exchange": {"ccxt_config": {"urls": {"api": {"private": "https://api.hyperliquid.xyz"}}}}}), "utf-8")
    cmd = ["freqtrade", "trade", "-c", str(testnet.config_path(ROOT, "hyperliquid")), "-c", str(over),
           "--db-url", f"sqlite:///{tmp_path}/t.sqlite", "--logfile", str(tmp_path / "log")]
    if os.environ.get("S03_FT_EXTRA_CONFIG"):
        cmd[4:4] = ["-c", os.environ["S03_FT_EXTRA_CONFIG"]]
    cmd += ["-c", str(ROOT / "tests" / "limits-test.json")]                 # v2.23：风险限制没有默认值（只用于测试的示例值）
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode != 0
    log = (tmp_path / "log").read_text("utf-8") if (tmp_path / "log").exists() else ""
    assert "接口地址不是模拟盘" in log + r.stderr + r.stdout


# ------------------------------------------------------------------ v2.17：Bitget / Bybit / Gate / OKX
def _cfg_api(e):
    return testnet.offline_api(json.loads(testnet.config_path(ROOT, e).read_text("utf-8"))["exchange"])


@pytest.mark.parametrize("name,make,ok", [
    ("bybit", lambda: _cfg_api("bybit"), True),
    ("bybit", lambda: ccxt.bybit(), False),                                         # 正式环境 api.bybit.com
    ("okx", lambda: _cfg_api("okx"), True),
    ("okx", lambda: ccxt.okx({"options": {"sandboxMode": True}}), False),           # 少了请求头
    ("okx", lambda: ccxt.okx(), False),
    ("bitget", lambda: _cfg_api("bitget"), True),
    ("bitget", lambda: ccxt.bitget(), False),                                       # 同域名但没切模拟盘
    ("gate", lambda: _cfg_api("gate"), True),
    ("gate", lambda: ccxt.gate({"options": {"sandboxMode": True}}), False),         # 只开选项、地址还是正式环境
    ("gate", lambda: ccxt.gate(), False),
])
def test_venue_rules_new_exchanges(name, make, ok):
    assert (V.venue_problems(name, [make()], False) == []) is ok


def test_ccxt_set_sandbox_mode_matches_our_okx_and_gate_configs():
    """我们的配置与 ccxt 自己的 set_sandbox_mode 结果一致（OKX 加头；Gate 换到新测试网域名）。"""
    o = ccxt.okx()
    o.set_sandbox_mode(True)
    assert V.venue_problems("okx", [o], False) == []
    g = ccxt.gate()
    g.set_sandbox_mode(True)
    assert V.venue_problems("gate", [g], False) == []


def test_gate_config_has_no_production_or_dead_testnet_host():
    api = _cfg_api("gate")
    hosts = V.api_hosts(api.urls["api"], api.hostname)
    assert hosts == {"api-testnet.gateapi.io"}
    raw = testnet.config_path(ROOT, "gate").read_text("utf-8")
    assert "fx-api-testnet.gateio.ws" not in raw and "api.gateio.ws" not in raw
    assert json.loads(raw)["order_types"]["stoploss"] == "limit"                     # freqtrade：Gate 只支持限价止损单


@pytest.mark.parametrize("e,path,api,header", [
    ("bitget", "v2/mix/order/place-order", ["private", "mix"], "PAPTRADING"),
    ("okx", "trade/order", "private", "x-simulated-trading"),
])
def test_signed_requests_carry_demo_header(e, path, api, header):
    """同域名的模拟盘靠请求头切换：按配置建的 ccxt 对象签名后的请求必须带上它（只生成请求，不发送）。"""
    a = _cfg_api(e)
    a.apiKey, a.secret, a.password = "k", "s", "p"
    r = a.sign(path, api, "POST", {"symbol": "BTCUSDT"})
    h = {**(a.headers or {}), **(r["headers"] or {})}
    assert h.get(header) == "1"
    plain = getattr(ccxt, e)()
    plain.apiKey, plain.secret, plain.password = "k", "s", "p"
    r = plain.sign(path, api, "POST", {"symbol": "BTCUSDT"})
    assert header not in {**(plain.headers or {}), **(r["headers"] or {})}


@pytest.mark.parametrize("e,n", [("bitget", 3), ("okx", 3), ("bybit", 2), ("gate", 2)])
def test_env_vars_per_exchange(tmp_path, e, n):
    assert len(testnet.ENV_VARS[e]) == n
    body = "".join(f"{k}=v{i}\n" for i, k in enumerate(testnet.ENV_VARS[e]))
    _, p = testnet.read_env_file(env_file(tmp_path, body), e)
    assert p == []
    _, p = testnet.read_env_file(env_file(tmp_path, body.split("\n", 1)[1]), e)       # 少一个变量
    assert any("缺少" in x for x in p)
    assert (ROOT / "deploy" / f"testnet-{e}.env.example").exists()


@pytest.mark.skipif(not _reachable(T + "/info"), reason="需要外网")
@pytest.mark.parametrize("e,override,msg", [
    ("okx", {"headers": {"x-simulated-trading": "0"}}, "x-simulated-trading"),
    ("bitget", {"options": {"sandboxMode": False}}, "sandboxMode"),
    ("gate", {"urls": {"api": {"private": {"futures": "https://api.gateio.ws/api/v4"}}}}, "api.gateio.ws"),
])
def test_real_freqtrade_refuses_when_demo_switched_off(tmp_path, e, override, msg):
    over = tmp_path / "o.json"
    over.write_text(json.dumps({"dry_run": True, "exchange": {"ccxt_config": override}}), "utf-8")
    cmd = ["freqtrade", "trade", "-c", str(testnet.config_path(ROOT, e))]
    if os.environ.get("S03_FT_EXTRA_CONFIG"):
        cmd += ["-c", os.environ["S03_FT_EXTRA_CONFIG"]]
    cmd += ["-c", str(ROOT / "tests" / "limits-test.json")]                 # v2.23：风险限制没有默认值（只用于测试的示例值）
    cmd += ["-c", str(over), "--db-url", f"sqlite:///{tmp_path}/t.sqlite", "--logfile", str(tmp_path / "log")]
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=180)
        out = r.stdout + r.stderr
    except subprocess.TimeoutExpired as x:                                         # 守卫失效时机器人会一直运行
        pytest.fail(f"freqtrade 没有拒绝启动：{(x.stderr or b'')[-500:]}")
    log = (tmp_path / "log").read_text("utf-8") if (tmp_path / "log").exists() else ""
    assert "fw_testnet_only" in log + out and msg in log + out
