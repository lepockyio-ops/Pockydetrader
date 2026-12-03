"""交易所官方模拟盘守卫（v2.16，v2.17 扩展到 Bitget / Bybit / Gate / OKX）：配置标了 fw_testnet_only 时，机器人只能连接交易所的
官方模拟盘或测试网。

freqtrade 在 dry_run = false 时会真实下单。官方模拟盘的订单用虚拟资金，但下单路径和实盘一样，所以必须确认 freqtrade 实际使用的
ccxt 对象（同步、异步）真的指向模拟环境。各交易所的切换方式不同，规则按交易所写：
  - 独立域名（Binance demo-fapi、Bybit api-demo、Gate api-testnet.gateapi.io、Hyperliquid testnet）：接口主机必须全部在白名单里；
  - 同域名 + 请求头（OKX x-simulated-trading: 1、Bitget PAPTRADING: 1）：主机只能是该交易所的正式域名，并且必须带上切换模拟盘的
    选项 / 请求头（ccxt 按 options["sandboxMode"] 加头；OKX 的头在 ccxt 对象的 headers 里）；
  - Hyperliquid 还要求 sandboxMode（签名里的链标识随它切换）；
  - 一律不允许 WebSocket（各家模拟盘的 WebSocket 地址不同，ccxt 里有的还指向旧地址，统一走 REST）。
任何一项不满足：bot_start 报错，入场检查拒绝。只依赖标准库。
"""
from __future__ import annotations

from urllib.parse import urlparse

# hosts：允许的接口主机；options / headers：ccxt 对象上必须有的取值（键不区分大小写的请求头）。
RULES = {
    # 已核验（2026-12-03）：Binance 文档 USDⓈ-M 测试环境 REST = demo-fapi.binance.com；ccxt 4.5.95 的 demo 地址另用 demo-dapi、
    # demo-api 与旧测试网 binancefuture.com 的几个主机（都不是生产环境）。
    "binance": {"hosts": frozenset({
        "demo-fapi.binance.com", "demo-dapi.binance.com", "demo-api.binance.com", "demo-fstream.binance.com",
        "demo-stream.binance.com", "demo-ws-api.binance.com",
        "testnet.binancefuture.com", "fstream.binancefuture.com", "dstream.binancefuture.com"})},
    # Hyperliquid 文档：测试网 API = api.hyperliquid-testnet.xyz
    "hyperliquid": {"hosts": frozenset({"api.hyperliquid-testnet.xyz"}), "options": {"sandboxMode": True}},
    # Bybit：REST = api-demo.bybit.com（用户提供的文档要点；ccxt 4.5.95 的 demotrading 地址一致）
    "bybit": {"hosts": frozenset({"api-demo.bybit.com"})},
    # Gate：TestNet REST = api-testnet.gateapi.io/api/v4（已核验可访问；旧域名 fx-api-testnet.gateio.ws 返回 502，不在白名单）
    "gate": {"hosts": frozenset({"api-testnet.gateapi.io"}), "options": {"sandboxMode": True}},
    # OKX：同域名，请求头 x-simulated-trading: 1（用户提供的文档要点；ccxt set_sandbox_mode 的做法相同）
    "okx": {"hosts": frozenset({"www.okx.com", "my.okx.com", "app.okx.com", "aws.okx.com"}),
            "options": {"sandboxMode": True}, "headers": {"x-simulated-trading": "1"}},
    # Bitget：同域名，请求头 paptrading: 1（用户提供的文档要点；ccxt 在 options.sandboxMode 时签名阶段加 PAPTRADING: 1）
    "bitget": {"hosts": frozenset({"api.bitget.com"}), "options": {"sandboxMode": True}},
}
TESTNET_HOSTS = {k: v["hosts"] for k, v in RULES.items()}     # 兼容 v2.16
SUPPORTED = tuple(RULES)


def api_hosts(urls_api, hostname: str | None = None, include_ws: bool = False) -> set:
    """ccxt urls["api"]（字符串或嵌套字典）里 REST 地址的主机名；{hostname} 占位符按 ccxt 对象的 hostname 替换。
    ws:// / wss:// 地址默认不算：守卫要求 WebSocket 关闭（freqtrade 不会建 WebSocket 连接），而 ccxt.pro 对象里留着正式环境的
    WebSocket 地址（例如 Gate、Bitget、Bybit、OKX），检查它们没有意义。"""
    out, stack = set(), [urls_api]
    while stack:
        v = stack.pop()
        if isinstance(v, dict):
            stack.extend(v.values())
        elif isinstance(v, (list, tuple)):
            stack.extend(v)
        elif isinstance(v, str) and "://" in v:
            if not include_ws and v.lower().startswith(("ws://", "wss://")):
                continue
            if hostname:
                v = v.replace("{hostname}", hostname)
            out.add((urlparse(v).hostname or "").lower())
    return out


def venue_problems(exchange_name: str, apis: list, ws_enabled: bool) -> list[str]:
    """apis：freqtrade 的 ccxt 对象（_api、_api_async）。返回问题列表；空列表 = 只连官方模拟盘 / 测试网。"""
    name = str(exchange_name or "").lower()
    if name not in RULES:
        return [f"交易所 {exchange_name} 没有受支持的官方模拟盘（支持：{', '.join(SUPPORTED)}）"]
    rule = RULES[name]
    probs = []
    if ws_enabled:
        probs.append("WebSocket 已启用：官方模拟盘配置必须设 exchange.enable_ws = false")
    if not apis:
        probs.append("拿不到 freqtrade 的交易所对象，无法核对接口地址")
    for api in apis:
        urls = getattr(api, "urls", None) or {}
        hosts = api_hosts(urls.get("api"), getattr(api, "hostname", None))
        bad = sorted(h for h in hosts if h not in rule["hosts"])
        if bad:
            probs.append(f"接口地址不是模拟盘：{bad}")
        if not hosts:
            probs.append("接口地址为空")
        opts = getattr(api, "options", None) or {}
        for k, v in (rule.get("options") or {}).items():
            if opts.get(k) != v:
                probs.append(f"ccxt options.{k} 不是 {v}（{name} 靠它切到模拟盘）")
        hdrs = {str(k).lower(): str(v) for k, v in (getattr(api, "headers", None) or {}).items()}
        for k, v in (rule.get("headers") or {}).items():
            if hdrs.get(k.lower()) != v:
                probs.append(f"缺少请求头 {k}: {v}（{name} 靠它切到模拟盘）")
    return sorted(set(probs))
