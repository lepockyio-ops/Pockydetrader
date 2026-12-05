# Pockydetrader：freqtrade 自动交易框架（Binance USDⓈ-M 永续 · v2.26 · 默认策略 MartinLukPullback）

仓库：https://github.com/lepockyio-ops/Pockydetrader（v2.26 起由 freq-trader 改名；Python 包名 `s03ft`、`fwresearch` 不变）。

这是一个基于 [freqtrade](https://www.freqtrade.io/) 2026.10、**不含交易策略的框架**，交易规则由你写成一个继承 `FrameworkStrategy` 的策略接入。框架已经提供：

- 风控：止损护栏、按风险定仓、逐仓杠杆与强平距离、事件窗口、总风险与相关性、交易所端止损、Protections；
- 资产类别接口（v2.14）：交易所的美股永续（例如 Binance 的 TSLA/USDT:USDT）按美股交易时段、休市与个股事件管理，默认不启用；
- 模拟盘与回测的交易所端口（v2.15）：Binance、OKX、Hyperliquid 三套现成配置，加密货币与美股永续都能跑，只用公开行情、不需要密钥；
- 交易所官方模拟盘（v2.16–v2.17）：Binance、Bybit、Bitget、OKX 的 Demo Trading，Gate TestNet，Hyperliquid testnet，用虚拟资金走真实下单路径；框架守卫保证只连模拟环境；
- 监控告警、官方事件日历、复盘指标；
- 研究前端：找想法、筛因子、统计检验；
- 由 OpenClaw agent 运营，以及一键部署脚本。

默认交易对是 BTC、ETH、SOL、BNB、HYPE 五个 USDT 永续，`dry_run = true`。v2.23 起默认策略是 `MartinLukPullback`（趋势回踩代理，**未经验证**，见 `docs/REFERENCE.md` 的审查结论）；空白模板 `MyStrategy` 仍可用。

**风险配置**：默认策略 MartinLukPullback 自带一组按回测推导的默认值（单笔风险 0.406%、总在险风险 2.03%，按你设定的 15% 最大回撤推导），并开启弹性风险（回撤越深风险越小）；配置 `fw_limits` / `fw_risk_scaling` 填了值就覆盖。换成空白模板或其他没有默认值的策略时，必须在 `fw_limits` 填写，否则拒绝启动。最大同时持仓数、相关性限制、最长持仓默认不限。哪些条件建议改、怎么定，见第 4 节的“交易条件：建议你检查和填写的项”。

> **风险提示**：本仓库是研究与流程工具，不构成投资建议，不保证收益。任何策略都必须先通过 G1–G8 验证门槛，实盘（关闭 dry_run）只能由你本人操作（G9）。

**你是 AI agent？** 先读 [`AGENTS.md`](AGENTS.md)。要把整套流程交给 OpenClaw 运营，读 [`OPENCLAW.md`](OPENCLAW.md)。

---

## 目录

1. [这个仓库能做什么、不能做什么](#1-这个仓库能做什么不能做什么)
2. [准备环境](#2-准备环境)
3. [10 分钟本地试跑（不需要任何密钥）](#3-10-分钟本地试跑不需要任何密钥)
4. [配置清单：要改哪些文件](#4-配置清单要改哪些文件)
5. [接入你的策略（3 步）](#5-接入你的策略3-步)
6. [从想法到上线的完整流程](#6-从想法到上线的完整流程)
7. [可选：接入 Vibe-Trading 找想法](#7-可选接入-vibe-trading-找想法)
8. [部署到服务器、交给 OpenClaw 运营](#8-部署到服务器交给-openclaw-运营)
9. [日常命令速查](#9-日常命令速查)
10. [常见问题](#10-常见问题)
11. [文档地图](#11-文档地图)

---

## 1. 这个仓库能做什么、不能做什么

| 能做 | 不能做 / 不会做 |
|---|---|
| 把你的交易规则变成 freqtrade 策略，回测、dry-run、实盘用同一份代码 | 替你想出能赚钱的策略；示例策略 `SmaCrossExample` 只用来验证框架能跑通 |
| 对任何策略执行风控（策略不覆盖框架回调时）：止损随订单绑定、止损距离 0.8–3%、单笔风险、总风险（含挂单）、强平距离 ≥ 3 倍止损、相关性、事件窗口、最长持有；检查出错一律拒绝入场。保证范围与已知缺口见 `docs/FRAMEWORK.md`、`docs/REFERENCE.md` | 让策略绕过这些风控；保证回测与实盘成交一致 |
| 研究前端：登记想法 → 筛因子（跨币种比较）→ 研究矩阵 → 统计检验（Deflated Sharpe、PBO 等） | 把统计检验“通过”当作收益保证 |
| 由 OpenClaw agent 通过统一命令 `s03ft` 运维、研究、复盘 | 让 agent 接触交易所密钥、改配置、恢复交易或关闭 dry_run |

阈值标注贯穿整个仓库：**用户设定** = 你决定；**示例值** = 默认值，未经验证；**经数据验证** = 有回测证据。

## 2. 准备环境

| 需要 | 版本 / 说明 | 必须？ |
|---|---|---|
| Linux（服务器按 Ubuntu / Debian 写）或 macOS | — | 是 |
| Python | **3.12 及以上**（freqtrade 2026.10 不再支持 3.11；Ubuntu 24.04 / Debian 13 自带 3.12+，Ubuntu 22.04 需另装） | 是 |
| freqtrade | 2026.10（`pip install -e ".[trade]"` 会装这个版本） | 是 |
| 网络 | 能访问 Binance 合约 API。所在地区访问不了时，本地试跑用 `user_data/config-test-okx.json`（OKX 公开数据） | 是 |
| Binance API Key | 只勾选“读取”和“合约交易”，**不开提现**，限制服务器 IP；只在 dry-run 之后需要 | 后期 |
| OpenClaw | 2026.10.8 已验证；**需要 Node ≥ 24.22.1 或 ≥ 26.12.1** | 部署时 |
| Vibe-Trading | `vibe-trading-ai==0.1.18`，装在独立虚拟环境 | 可选 |

**密钥规则**：交易所 Key 只放在服务器上 root 0600 的 `/etc/s03/ft-trader.env`，不写进仓库，也不贴进任何聊天（包括发给 AI）。

## 3. 10 分钟本地试跑（不需要任何密钥）

```bash
git clone https://github.com/lepockyio-ops/Pockydetrader.git && cd Pockydetrader
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[trade,test]"                     # 安装 freqtrade 2026.10 和统一命令 s03ft
pytest -q                                          # 约 350 个测试；没有本地行情数据时，少数回测测试会跳过

# 本地试跑用 OKX 公开数据（不需要账号）；有 Binance 访问的话把配置换成 user_data/config.json
export S03_FT_CONFIG=user_data/config-test-okx.json
freqtrade download-data -c $S03_FT_CONFIG --timeframes 1d 15m 1m --timerange 20250101- --trading-mode futures

# 筛因子：5 个币 → 自动用跨币种比较，报告写到 research/lab/
s03ft lab factors --tf 1d

# 自检：空白模板时会有一项 ✗“仍是空白模板”，这是正常的
s03ft doctor --research

# 用示例策略回测，确认整条链路能跑通（结果不代表可交易）
freqtrade backtesting -c $S03_FT_CONFIG --strategy SmaCrossExample --strategy-path examples/strategies \
  --timerange 20261001- -p SOL/USDT:USDT BTC/USDT:USDT
```

这几条命令在 2026-10-28 的一台干净机器上跑通过：5 个币的日线来自 OKX，HYPE 从 2025-02-21 上市起有数据。

## 4. 配置清单：要改哪些文件

| 文件 | 改什么 | 谁来改 | 默认 |
|---|---|---|---|
| `user_data/config.json`（部署后是 `/etc/s03/ft-config.json`） | `"strategy"`（你的策略类名）、`fw_limits`（风险限制，**必填**）、`pair_whitelist`（交易对）、`fw_trade_direction` 与 `fw_pair_directions`（交易方向）、`fw_asset_classes`（美股永续等资产类别）、`max_open_trades`、`stake_currency` | 你 | `MartinLukPullback`；`fw_limits` 全部为空（必须填）；BTC、ETH、SOL、BNB、HYPE；多空都做（`both`）；持仓数不限（`-1`）；`dry_run: true` |
| `user_data/strategies/MyStrategy.py` | 你的策略 | 你 | 空白模板 |
| `user_data/strategies/framework_base.py` 的 `FW_DEFAULTS` | 框架风险参数（单笔风险、总风险、杠杆上限、维持保证金估计）；也可以在策略的 `framework_params()` 里覆盖 | 你（谨慎） | 均为示例值 |
| `/etc/s03/ft-trader.env` | Binance API Key、freqtrade API 账号（`install.sh` 生成模板） | 只能是你 | 空 |
| `/etc/s03/events.env`、`/etc/s03/heartbeat.env` | BLS 要求的联系邮箱、外部心跳地址 | 你 | 空 |
| `monitor/monitor.toml`（由 `monitor.example.toml` 复制） | 告警阈值、交易对 | 你 | 5 个交易对，示例阈值 |
| OpenClaw 配置（合并 `deploy/openclaw/openclaw.s03.json5`） | hooks token、模型 id；装了 Vibe-Trading 时把 `mcp.servers["vibe-trading"].enabled` 改为 `true` | 你 | Vibe-Trading 关闭 |
| `/etc/s03/blockbeats.env` | BlockBeats API Key（只放这一个）；新闻守卫（与 Odaily 同时必需）和研究 MCP 共用 | 你 | 启用新闻守卫时必填 |
| `/etc/s03/vibe-trading.env` | 只放大模型配置，绝不放交易所密钥 | 你 | 不填也能用因子库和行情工具 |
| `/etc/s03/testnet-<交易所>.env` 或 `~/.config/s03/testnet-<交易所>.env`（v2.16） | 官方模拟盘的凭据（各交易所模拟盘单独创建的 API Key；OKX、Bitget 另有 Passphrase；Hyperliquid 测试网地址 + API 钱包私钥），权限 600 | 只能是你 | 不用官方模拟盘时不需要 |

**增减交易对**：
1. 在 `config.json`（服务器上是 `/etc/s03/ft-config.json`）的 `exchange.pair_whitelist` 里删掉或追加交易对，写法是 `XXX/USDT:USDT`（Binance USDⓈ-M 永续）。
2. 同步修改 `monitor/monitor.toml`（服务器上是 `/etc/s03/monitor.toml`）的 `pairs`，两边必须一致（`s03ft doctor` 会检查）。
3. 下载新币的数据：`freqtrade download-data -c <配置> -p XXX/USDT:USDT --timeframes 1d 15m --trading-mode futures`（相关性检查需要日线）。
4. 新币可以在 `framework_base.py` 的 `maint_margin_est` 里补维持保证金率（以 Binance 杠杆档位表为准），否则按 `_default`（2.5%，估计值）。
5. 重启 freqtrade（`sudo systemctl restart s03-freqtrade`）和监控（`s03-ft-monitor`）。新币上线前同样要过研究流程和 dry-run。

**交易方向**（v2.13，用户设定）：在同一个配置文件里设置，不需要改策略。
- `"fw_trade_direction": "both"`：多单和空单都做（默认）；`"long"`：只做多；`"short"`：只做空。
- `"fw_pair_directions": {"HYPE/USDT:USDT": "long"}`：按交易对覆盖（没写的交易对用 `fw_trade_direction`）。
- 不允许的方向：策略的信号在生成时就被清掉，下单前框架再查一次；取值无效时机器人启动报错，入场检查一律拒绝。回测也按这个设置执行。
- 策略里用 `enter_long` / `enter_short` 写信号，止损写在 `fw_stop`：多单在入场价下方，空单在上方。

**运行安全与记录（v2.21，按外部审计修正）**：
- 重启后进入 **PAUSED**（`initial_state: paused`）：持仓照常管理，不开新仓，由你 `/start` 恢复；监控对“STOPPED 且有持仓”发 critical 告警。
  模拟盘与官方模拟盘配置仍是 `running`（重启后自动恢复开仓）。
- 下单价越过计划的入场价上限 / 下限（freqtrade 实盘会把自定义价格夹到对手价 ± `custom_price_max_distance_ratio` 以内，回测不夹）时拒绝入场；
  配置里的这个比例调到 0.05。
- 实盘开着交易所端止损时，交易所上没有挂着的止损单就不算“止损已生效”：价格穿过框架止损立即市价离场；止损单缺失超过 60 秒（`stop_missing_exit_sec`，示例值）
  以 `fw_no_exchange_stop` 市价离场。dry-run 不受影响（freqtrade 在 dry-run 里自己做本地止损检查）。
- 总开关（可选，默认关闭，阈值由你设定）：
  ```json
  "fw_kill_switch": {"enabled": true, "daily_dd_pct": 3.0, "state_file": "fw_kill.json"}
  ```
  当日（UTC）权益回撤 ≥ 阈值时，全部持仓以 `fw_kill` 市价离场、拒绝一切新开仓。状态写在 `user_data/fw_kill.json`，重启后仍生效；
  只能由你删除这个文件（或把 `killed` 改成 false）解除。权益 = freqtrade 的可用资金 + 持仓按最新收盘价的浮动盈亏（估计值）。回测不使用。
- maker 方式拿不到订单簿时拒绝入场（以前会悄悄改成直接成交）。新闻守卫文件过期或缺失时，框架照旧放行，监控发 `news_guard_stale` 告警。
- 记录：启动日志打印代码文件哈希和最终生效参数（及其哈希）；每笔交易的 custom data 有 `fw_version`（代码 / 参数哈希）、`fw_plan`（完整计划、
  实际下单方式、生效的风险参数）、`exec_entry` / `exec_exit`（信号价、下单价、成交价、止损价、滑点）。设置环境变量 `S03_EXEC_LOG=<路径>`
  时同时追加 JSON 行，便于按币种和时段统计实际滑点与成交率。
- 研究回测默认用 1 分钟撮合明细（`--timeframe-detail 1m`，`S03_TIMEFRAME_DETAIL=none` 可关闭，不推荐）；缺 1 分钟数据算数据缺口，判定最多“证据不足”。
  研究配置与实盘配置（`S03_LIVE_CONFIG`，默认 `/etc/s03/ft-config.json`）的入场方式按更严格的一方决定是否必须过 `fillthru`。

**入场下单方式：直接成交或挂单（v2.19；v2.20 起默认三种都开放，由策略逐个信号选）**：配置 `fw_entry`（用户设定）。

| 下单方式 | 挂单价格（做多为例，做空相反） | 等待（示例值） | 适合 |
|---|---|---|---|
| `taker` | 对手价（卖一），基本立刻成交 | `taker_wait_min` 3 分钟 | 要求一定成交 |
| `maker` | 同侧最优价（买一）；回测里没有订单簿，按 freqtrade 给的价格 | `max_wait_min` 60 分钟 | 省手续费，接受部分信号不成交 |
| `limit` | 策略在信号行写的 `fw_entry_price`（例如回踩位）；比卖一还高时按卖一 | `max_wait_min` 60 分钟 | 回踩入场、突破后等回撤 |

- `mode = "auto"`（默认）：三种都开放。策略在信号行写 `fw_entry_mode`（`taker` / `maker` / `limit`）指定这一笔怎么下；没写时，有 `fw_entry_price` 就挂 limit，
  否则直接成交（与 v2.18 及以前相同）；写了无效值拒绝入场。`mode` 设成 `taker` / `maker` / `limit` 则锁定只用一种（忽略信号里的选择）。
- 示例策略 `SmaCrossExample` 写的是 `fw_entry_mode = "taker"`，改成 `"limit"` 就按它的回踩价挂单（实测：同一区间 11 笔 → 9 笔，与锁定 limit 模式一致）。

```json
"fw_entry": {"mode": "auto", "max_wait_min": 60, "taker_wait_min": 3, "cancel_on_opposite_signal": true, "limit_fallback": "skip"},
"unfilledtimeout": {"entry": 60, "exit": 10, "exit_timeout_count": 0, "unit": "minutes"}
```
- v2.20 起所有配置的 `unfilledtimeout.entry` 改为 60 分钟（freqtrade 的硬上限，必须不小于会用到的最长等待）；直接成交单 3 分钟未成交由框架撤单（以前由 freqtrade 撤）。
- 三种模式都不超过 `fw_entry_cap`。计划止损按**挂单价**过护栏，仓位和杠杆也按挂单价算；挂单期间按下单数量计入总在险风险（挂单会占用 `max_open_trades` 的名额）。
- 挂单期间框架每轮检查，出现下面任一情况就撤单：已部分成交（撤剩余，已成交部分马上挂止损）、挂满 `max_wait_min`、价格先穿过计划止损、最新 K 线出现反向信号
  （`cancel_on_opposite_signal`）、入场检查会拒绝的情况（事件窗口、资产类别的休市 / 收盘缓冲 / 个股事件、新闻守卫）。
- `unfilledtimeout.entry` 是 freqtrade 的硬上限，必须 ≥ 会用到的最长等待（auto / maker / limit：`max_wait_min`；锁定 taker：`taker_wait_min`；启动时检查，否则报错）。
- `limit` 模式下信号行没写 `fw_entry_price`：`limit_fallback = skip` 不下单（默认），`taker` 按对手价下单。示例策略 `SmaCrossExample` 写了回踩 EMA20 的挂单价（示例值）。
- 只挂 maker 单（post-only，会吃单时交易所直接拒单）：加 `"order_time_in_force": {"entry": "PO", "exit": "GTC"}`。freqtrade 2026.10 只在 Binance、Bybit、Bitget 上支持；
  OKX、Gate、Hyperliquid 只能用普通限价单（价格变动时可能变成吃单）；PO 只能配锁定的 maker / limit 模式（auto 和 taker 里有直接成交单，会被拒单）。`s03ft doctor` 会检查这些组合。
- **回测会高估挂单的成交**：freqtrade 只要 K 线碰到挂单价就算成交，模拟不了排队与逆向选择；回测也只用一个手续费率，不区分 maker / taker。
  所以研究流程把压力方案 `fillthru`（挂单价往更难成交的方向挪 0.1 个百分点，示例值）列为必需：锁定 maker / limit 时不能去掉；auto（默认）下，
  只用直接成交的策略可以在 `research_stress_waivers` 里写理由豁免。
  实测（OKX 数据，2026-10-05—10-26，BTC + SOL，示例策略）：taker 11 笔、limit 9 笔、limit + fillthru 5 笔——挂单策略对成交假设很敏感。
- 止盈仍是市价减仓，止损仍是交易所端止损单；没有改。**阶段挂单止盈止损**（v2.20 核对，未实现）：freqtrade 2026.10 每笔交易同一时刻只能有一张入场或离场挂单
  （再下新单会撤掉旧单），止损单只有一张；合约上挂着离场单时交易所止损单保留。所以可以做到“止盈分段依次挂限价单 + 每段成交后上移止损”，
  做不到“多段止盈同时挂在交易所”和“多张分段止损单”。见 `docs/REFERENCE.md`。

**美股永续（资产类别，v2.14，默认不启用，用户设定）**：交易所提供的股票永续合约走的是同一个交易所接口，
例如 Binance USDⓈ-M 的 TradFi 永续（`TSLA/USDT:USDT`、`NVDA/USDT:USDT`、`AAPL/USDT:USDT`…，USDT 结算）。
合约本身 24/7 可交易，但标的只在美股交易时段有价格：休市时指数停在最后一个值，开盘、财报后会跳空。所以框架按“资产类别”管理：
1. 把交易对同时写进 `exchange.pair_whitelist` 和 `fw_asset_classes.us_equity.pairs`（`monitor.toml` 的 `pairs` 也要同步）。
2. 按需要调 `us_equity` 的设置（默认值都是示例值）：
   - `calendar`：`nyse`（常规时段 09:30–16:00 美东，提前收盘日 13:00；已与 NYSE 公布的 2026–2028 休市表核对）；`calendar_params.session` 设 `extended` 时用 04:00–20:00 美东；临时休市写进 `extra_closed_dates`；
   - `entry_after_open_min` / `entry_before_close_min`：开盘后、收盘前各 15 分钟不新开仓；休市时一律不新开仓；
   - `flat_before_close_min`：>0 时每天收盘前平仓（不隔夜）；`flat_before_gap`：周末和节假日前平仓（`flat_before_gap_min` 分钟前）；
   - `events_file`：个股事件（财报、拆股等）JSON，格式见 `user_data/strategies/fw_assets.py`；事件前 `event_before_min`、后 `event_after_min` 不新开仓，`flat_before_event` 时事件前平仓。
     `events_required: true`（默认）时，实盘 / dry-run 里文件缺失、损坏或超过 `events_max_age_days` 未更新就拒绝这一类的新开仓；回测不因文件问题拒绝；
   - `params`：只能更严格的风险参数，例如 `{"risk_per_trade": 0.0025, "max_position_leverage": 5, "stop_min_pct": 1.2}`。可覆盖：`risk_per_trade`、`max_position_leverage`、`stop_max_pct`、`max_hold_days`（只能调小），`stop_min_pct`、`liq_to_stop_multiple`、`round_trip_cost`、`funding_est`（只能调大）。放宽会让机器人启动报错。
3. 下载数据：`freqtrade download-data -c <配置> -p TSLA/USDT:USDT --timeframes 1d 15m --trading-mode futures`（Binance 2026 年 1 月起才有这些合约，历史很短）。
4. 运行 `s03ft doctor`：检查类别配置、类别交易对在白名单里、要求的事件文件可用。
- 交易所把合约标为 TradFi、却没有写进任何类别的交易对，框架一律拒绝入场。没有写进类别的交易对仍按加密货币（24x7）处理。
- 前提由你自己确认：Binance 账户的 KYC、TradFi 永续的协议与所在地区限制（美国等地区不可用）。框架不连接账户、不替你签任何协议。
- 不支持：链上代币化股票（例如 Binance Wallet 里的 Ondo 代币化美股）。它要钱包签名、不在 freqtrade 支持的交易所接口里。
  Binance 的 `binance-tokenized-securities-info` 是只读的 Wallet Skill（查代币化股票的行情、公司行动、市场状态），可以作为 agent 找资料的参考，不能下单；需要交易的 `binance-agentic-wallet` 要签名，本框架不接入。
- 风险与未核验项见 `docs/REFERENCE.md` 的“美股永续”。

**模拟盘与回测：Binance / OKX / Hyperliquid（v2.15）**：三套现成配置，只用交易所的公开行情接口，**不需要也不要填任何 API 密钥**。
配置都标了 `"fw_sim_only": true`：框架在实盘模式下拒绝启动（`dry_run` 改成 false 也一样），实盘请用你自己审核过的 `config.json`。

| 交易所 | 配置 | 结算 | 交易对（v2.18：全市场 + 流动性过滤） | 美股永续（自动归到 `us_equity`） | 本环境验证 |
|---|---|---|---|---|---|
| Binance USDⓈ-M | `user_data/config-sim-binance.json` | USDT | 全部 USDT 永续 | TradFi 永续（例如 TSLA、NVDA、AAPL、SPY、QQQ） | 配置通过 freqtrade 校验；**未实测**（Binance API 对本环境返回 451） |
| OKX 永续 | `user_data/config-sim-okx.json` | USDT | 全部 USDT 永续（2026-12-03 过滤后 103 个） | OKX 股票永续（instCategory 3） | 全市场列表、下载数据、回测、模拟盘启动 |
| Hyperliquid | `user_data/config-sim-hyperliquid.json` | USDC | 全部 USDC 永续 + HIP-3 xyz 市场（2026-12-03 过滤后 54 个） | xyz 股票与美股指数（例如 `XYZ-TSLA`、`XYZ-SP500`） | 全市场列表、取数据、回测、模拟盘启动 |

```bash
s03ft sim list                                                      # 三套配置的检查（模拟盘、无密钥、资产类别）
s03ft sim pairs --exchange okx                                      # v2.18：算出此刻的全市场交易对（流动性过滤后），存成固定列表
s03ft sim data --exchange okx --timerange 20260901-                 # 按固定列表下载回测数据（K 线、标记价、资金费；全市场要 10 分钟以上）
s03ft sim data --exchange hyperliquid --timeframes 1d --timerange 20260301- --prepend   # 往前补日线（策略的日线指标需要足够长的历史）
s03ft sim backtest --exchange okx --strategy MyStrategy --timerange 20261001-20261120
s03ft sim dryrun --exchange hyperliquid --strategy MyStrategy       # 前台运行模拟盘（Ctrl+C 停止）
```

- **全市场交易对（v2.18，用户设定）**：模拟配置和官方模拟盘配置不再写死交易对，用 freqtrade 的动态列表取所在交易所的全部永续（USDT 或 USDC 结算），
  每 30 分钟刷新。模拟配置再过一遍流动性过滤（阈值都是示例值）：24 小时成交额 ≥ 500 万（`VolumePairList.min_value`）、上线 ≥ 30 天（`AgeFilter`）、
  买卖价差 ≤ 0.3%（`SpreadFilter`；Hyperliquid 行情没有买卖价，不用这一项）。OKX 的行情接口不给合约成交额，改按最近 24 根 1 小时 K 线计算（每小时刷新）。
  官方模拟盘的成交量是模拟出来的，只取全部交易对、不按成交量过滤。实盘模板 `config.json` 仍是 5 个币，没有改。
- **美股合约自动归类**：`us_equity` 打开了 `auto_tradfi`，交易所标为股票的合约（OKX instCategory 3、Bitget isRwa、Binance TradFi、Hyperliquid HIP-3）自动按
  NYSE 日历处理，不用逐个写进 `pairs`。商品、外汇、非美国指数、港股 / A 股 / 韩股 / 日股 / 台股 / 印度股、未上市公司（例如 ANTHROPIC、OPENAI、SPCX）
  在默认排除名单 `fw_assets.DEFAULT_TRADFI_EXCLUDE` 里：它们写进了 `pair_blacklist` 不进白名单，即使进来框架也会拒绝入场。
  交易所不提供“上市地 / 交易时段”字段，这份名单是按 2026-12-03 的上架情况整理的（模型推断）；新上的非美股合约要你自己加进 `us_equity.exclude`（正则）和 `pair_blacklist`。
- 回测不支持动态列表：`s03ft sim data / backtest` 用 `s03ft sim pairs` 存下的固定列表（`user_data/pairs/sim-<交易所>.json`；没有时先自动算一次）。
  这是**现在**满足流动性条件的交易对，拿它回测过去有幸存者偏差（过去下架或流动性差的币不在里面），结果会偏乐观。
- v2.23 起同时持仓数默认不限（`max_open_trades = -1`），只由你设定的总在险风险约束；交易对越多，同时持仓可能越多，总名义价值可能超过权益（见第 4 节的杠杆风险）。
- 模拟配置里 `us_equity.events_required` 是 `false`（没有个股事件文件也能模拟）；宏观事件日历仍按 `S03_EVENTS_REQUIRED`：回测命令默认设为 0，模拟盘需要事件文件（`s03ft events build`）或自行设为 0。
- **Hyperliquid**：每个周期只能取到最近 5000 根 K 线（15m 约 52 天），freqtrade 的 `download-data` 因此拒绝下载；`s03ft sim data` 改用 freqtrade 的逐对下载取这一段并与本地数据合并，**定期运行（例如每周）历史才会变长**。
  资金费每小时结算；交易所端止损只支持限价止损（配置已改为 `"stoploss": "limit"`，没有触发价类型设置）。HIP-3 市场只能逐仓，需要 `exchange.hip3_dexes`。
  HIP-3 市场由第三方部署：预言机价格、杠杆上限由部署方设定，部署方可以暂停交易并按标记价结算全部仓位（Hyperliquid 文档）。
- **OKX**：股票永续资金费 8 小时一次（本地数据：81 天 245 条）；`instCategory` 3 = 股票、4 = 商品，框架据此识别。账户能否交易股票永续取决于地区和 KYC，模拟盘不涉及。
- 所有数值（开收盘缓冲、单笔风险等）都是示例值；模拟盘结果不代表实盘成交。

**交易所官方模拟盘：Binance / Bybit / Bitget / OKX Demo Trading、Gate TestNet、Hyperliquid testnet（v2.16–v2.17）**：上面的 `s03ft sim` 是 freqtrade 在本机模拟撮合；
官方模拟盘则是 freqtrade 以 `dry_run = false` 运行、订单真的发到交易所的**测试环境**（虚拟资金），能检验下单、交易所端止损单、撤单、
部分成交、杠杆设置这些本机模拟测不到的环节。

| 交易所 | 配置 | 测试环境接口 | 凭据（放 env 文件） | 交易对（v2.18 起都是该模拟盘的全部永续） |
|---|---|---|---|---|
| Binance USDⓈ-M Demo Trading | `user_data/config-testnet-binance.json` | `demo-fapi.binance.com` | 在 [demo.binance.com](https://demo.binance.com/) 开启 Demo Trading 后，于 API 管理创建的 Key / Secret | 全部 USDT 永续 |
| Hyperliquid testnet | `user_data/config-testnet-hyperliquid.json` | `api.hyperliquid-testnet.xyz` | 测试网账户地址 + 在测试网 app 批准的 **API 钱包（agent wallet）私钥** | 全部 USDC 永续（不含 HIP-3 市场：测试网配置没有设 `hip3_dexes`，测试网上也没有 xyz） |
| Bybit Demo Trading（v2.17） | `user_data/config-testnet-bybit.json` | `api-demo.bybit.com`（freqtrade 原生 `demo_trading`） | Demo 账户里单独创建的 Key / Secret | 全部 USDT 永续 |
| Bitget Demo Trading（v2.17） | `user_data/config-testnet-bitget.json` | `api.bitget.com` + 请求头 `paptrading: 1` | 切到 Demo 模式后单独创建的 Demo Key / Secret / Passphrase | 全部 USDT 永续（Demo 里也有美股合约，自动归到 us_equity） |
| OKX Demo Trading（v2.17） | `user_data/config-testnet-okx.json` | `www.okx.com` + 请求头 `x-simulated-trading: 1` | 切到 Demo Trading 后单独创建的 Demo Key / Secret / Passphrase | 全部 USDT 永续（2026-12-03 共 144 个，含美股合约） |
| Gate TestNet（v2.17） | `user_data/config-testnet-gate.json` | `api-testnet.gateapi.io/api/v4` | 「Futures TestNet APIKeys」页签单独创建的 Key / Secret | 全部 USDT 永续 |

1. 准备凭据（只由你本人操作，**不要贴进任何对话**，也不要让 agent 代填）：
   - Binance：登录 demo.binance.com → 开启 Demo Trading → API 管理 → 创建 API。只用模拟盘的 Key，不要用生产环境的；
   - Hyperliquid：在 [测试网水龙头](https://app.hyperliquid-testnet.xyz/drip) 领 1,000 测试 USDC（要求这个地址在主网存过款）；
     在测试网 app 的 API 页面为这个账户批准一个新的 API 钱包，私钥只用来签名下单。**不要填主钱包私钥**，不要复用主网的 API 钱包地址；
   - Bybit / Bitget / OKX：先切到 Demo（模拟）模式，再在那里单独创建 API Key；正式账户的 Key 不能用、也不要用；
   - Gate：没有独立模拟盘，只有 TestNet；在 API 管理的「Futures TestNet APIKeys」页签单独创建 Key。
2. 复制模板并收紧权限（每个交易所一个模板：`deploy/testnet-<交易所>.env.example`）：
   ```bash
   mkdir -p ~/.config/s03
   cp deploy/testnet-hyperliquid.env.example ~/.config/s03/testnet-hyperliquid.env   # 服务器上放 /etc/s03/
   chmod 600 ~/.config/s03/testnet-hyperliquid.env && editor ~/.config/s03/testnet-hyperliquid.env
   ```
3. 检查并运行：
   ```bash
   s03ft testnet check --exchange hyperliquid --online      # 配置、凭据文件（只报变量名）、freqtrade 实际使用的接口地址、交易对
   s03ft testnet pairs --exchange hyperliquid               # v2.26：交易对体检，生成固定白名单（不需要凭据；建议每天一次）
   s03ft testnet run   --exchange hyperliquid --strategy MyStrategy   # 前台运行（Ctrl+C 停止）；默认用体检过的白名单
   s03ft testnet reconcile --exchange hyperliquid           # v2.26：只读对账；停机后、恢复运行前各跑一次
   ```

**测试网的交易对体检（v2.26）**：测试网的成交量和行情与主网不同，按测试网成交量选出的动态列表会混进大量停滞市场。
2026-12-05 实测 Hyperliquid testnet（经数据验证）：231 个永续市场里，56 个标为不可交易，59 个行情停滞（最新 1 小时 K 线超过 2 小时或 24 小时没有成交），
19 个没有任何 K 线，可用的只有 97 个。freqtrade 对停滞交易对每轮循环记一次“Outdated history”警告，对不可交易的交易对每次刷新列表都记一次过滤日志，
这就是测试网运行日志里几十万条过期 K 线警告的来源。`testnet pairs` 只保留“可交易 + 计价币一致 + 不在黑名单 + 最近有新鲜 K 线且有成交”的交易对，
写到 `user_data/pairs/testnet-<交易所>.json`，`testnet run` 默认使用它（`--dynamic` 改回动态列表）。行情会变，建议每天重跑一次。

**对账（v2.26）**：`testnet reconcile` 只读对比交易所测试环境的持仓、挂单（含条件单）和 freqtrade 数据库里的未平交易、未完成订单，
列出交易所有而数据库没有的持仓或残单、数据库有而交易所没有的交易或订单、数量不一致、有持仓却没有交易所端止损单。
它不撤单、不下单、不改数据库，凭据只从 env 文件读、不打印。发现差异时由你在交易所页面或 FreqUI 处理。

安全设计：
- 配置里不写凭据。凭据文件只接受这个交易所需要的变量（两个；OKX、Bitget 三个，含 Passphrase），权限不是 600 就拒绝；运行时清掉外部的 `FREQTRADE__*` 环境变量，避免它们改掉交易所或接口地址。
- 配置标了 `"fw_testnet_only": true`：框架在启动和每次入场前核对 freqtrade **实际建好的** ccxt 对象。只要有一个接口地址不是测试环境、Hyperliquid 没按测试网签名，
  或者启用了 WebSocket，机器人就拒绝启动、拒绝入场（已用真实 freqtrade 验证：用附加配置把地址改回主网时启动失败）。
  OKX、Bitget 的模拟盘和实盘是**同一个域名**，只靠请求头区分，所以守卫对它们另查切换开关：OKX 要求 ccxt 对象带 `x-simulated-trading: 1` 请求头，
  Bitget 要求 `sandboxMode = true`（ccxt 据此在签名时加 `PAPTRADING: 1`；测试会生成签名请求核对请求头）。去掉开关时 freqtrade 拒绝启动（已实测）。
- Gate：配置把 ccxt 里 Gate 的每一个 REST 地址都改成 `api-testnet.gateapi.io`；旧测试网域名 `fx-api-testnet.gateio.ws` 已失效（本环境实测 502），配置和守卫都不允许它。
- 用单独的数据库（`tradesv3.testnet-<交易所>.sqlite`），不和 dry-run 或实盘的记录混在一起。
- 宏观事件日历仍然生效：没有事件文件时会拒绝入场，测试时可以设 `S03_EVENTS_REQUIRED=0`。

限制：
- 测试环境是**独立的市场**。Hyperliquid 测试网的价格和成交量与主网不同（2026-12-03 同一时刻 BTC 测试网 59,646、主网 58,975），没有 xyz 美股市场；
  Binance 模拟盘的价格接近实盘，但 freqtrade 官方特意关闭了对它的支持（代码注释：“它是一个独立的市场，不是模拟的实盘市场”），这里是用 `_ft_has_params` 打开的。
  所以官方模拟盘适合检验**执行流程**，不适合评估策略收益。
- Binance Demo Trading 在本环境无法访问（HTTP 451），只核对了 freqtrade 实际使用的接口全部是 demo 主机；**下单流程未实测**。Hyperliquid 测试网的接口与行情已实测；因为没有凭据，**下单同样未实测**。
- Binance Demo Trading 只在部分国家和地区提供，不支持 TWAP、网格等功能（Binance FAQ）；Hyperliquid 测试网的领币规则以官方页面为准。
- v2.17 实测（2026-12-03，不带凭据，用 dry_run 覆盖启动）：OKX、Bitget、Gate 的配置都能启动并运行；Bybit 在本环境返回 403，只核对了接口主机，**未实测**。四家的下单都未实测（没有凭据）。
  Gate TestNet 的价格接近实盘但不同（BTC 59,237 对实盘 59,214.8）；Bybit 模拟盘的订单只保留 7 天、少数接口不支持；OKX 模拟盘不支持充提，交易对比实盘少（永续 194 个对 546 个）。
  Bitget 模拟盘：ccxt 用正式交易对加请求头（旧版 Bitget 模拟盘用 SUSDT-FUTURES 等虚拟产品类型），能否下单要用你的 Demo Key 实测确认。
筛因子默认用跨币种比较，至少要 5 个币；少于 5 个时自动改用单币择时口径（时间序列 IC）。

### 交易条件：建议你检查和填写的项（v2.23）

下表是换策略或上线前应该逐项确认的条件。**框架不替你选风险偏好**：必填项没有默认值；其余项的“当前值”只是示例值，不代表适合你或你的策略。

| 条件 | 位置 | 当前默认 | 含义 | 怎么定 |
|---|---|---|---|---|
| 单笔风险 `risk_per_trade` | 配置 `fw_limits`（或策略 `framework_params`） | 框架无默认；MartinLukPullback 0.406% | 一笔止损时亏权益的比例；仓位 = 权益 × 单笔风险 ÷（止损距离 + 成本） | 你的可接受最大回撤 ÷ 策略回测最大回撤（R），见下面的自动推导 |
| 总在险风险 `max_open_risk` | 配置 `fw_limits`（或策略 `framework_params`） | 框架无默认；MartinLukPullback 2.03% | 全部持仓与挂单按止损合计最多亏多少；持仓数不限时，它是唯一的合计上限 | ≥ 单笔风险；回测同时持仓峰值 × 单笔风险，表示这段回测里从未触发 |
| 弹性风险 `fw_risk_scaling` | 配置（或策略 `risk_scaling`） | 框架关闭；MartinLukPullback 开启，最大回撤 15% | 已实现回撤达到最大回撤的 33% / 50% / 67% 时，单笔与总在险风险按 0.75 / 0.5 / 0.25 倍执行，收复后自动恢复 | `max_dd_pct` 由你定；分档是示例值，可写 `tiers` 覆盖；`enabled: false` 关闭 |
| 最大同时持仓数 `max_open_trades` | 配置 | 不限（`-1`） | freqtrade 的持仓笔数上限 | 一般不需要设，由总在险风险约束；想限制就填正整数 |
| 相关性限制 `corr_threshold` | 配置 `fw_limits` | 关闭（`null`） | 与已有持仓 30 日相关系数超过它就拒绝 | 交易对多、走势同涨同跌时考虑开启，例如 0.8（示例值），开启后重新回测 |
| 最长持仓 `max_hold_days` | 配置 `fw_limits` | 关闭（`null`） | 持仓超过这么多天强制离场 | 不短于策略回测里的最长持仓，否则会改变策略结果 |
| 单笔最大杠杆 `max_position_leverage` | 策略 `framework_params` | 30（MartinLukPullback 设为 50） | 逐仓保证金的杠杆上限；只影响占用保证金和强平价，不影响名义价值 | 越低占用保证金越多、强平越远；不能低于让保证金放得下的最小值 |
| 强平距离倍数 `liq_to_stop_multiple` | 策略 `framework_params` | 3.0 | 强平价离入场价至少是止损距离的几倍；框架按它自动选杠杆 | 越大越安全、杠杆越低 |
| 止损距离范围 `stop_min_pct` / `stop_max_pct` | 策略 `framework_params` | 0.8% / 3.0% | 计划止损太近或太远就不开仓 | 按策略的止损分布定；超出范围的信号会被丢掉 |
| 成本 `round_trip_cost` / `funding_est` | 策略 `framework_params` | 每边 0.05% 手续费 + 0.03% 滑点；资金费按 10 天估 | 定仓时预留的成本 | 按你账户的实际费率（VIP 等级、返佣）改 |
| 交易方向 `fw_trade_direction` / `fw_pair_directions` | 配置 | 多空都做 | 允许哪个方向 | 按策略规格 |
| 入场方式 `fw_entry.mode` | 配置 | `auto` | taker / maker / limit | 见“入场下单方式” |
| 可用资金比例 `tradable_balance_ratio` | 配置 | 0.99 | freqtrade 能动用的余额比例 | 留出手续费与资金费的余量 |
| 总开关 `fw_kill_switch` | 配置 | 关闭 | 当日回撤达到阈值全部平仓 | 由你决定是否开启、阈值多少 |
| 回撤保护（Protections） | 框架固定 | 连亏止损暂停；1 日回撤 2%、7 日回撤 4% 暂停；平仓后冷却 60 分钟 | 自动暂停开仓 | 示例值；要改需要改框架（`protections` 属性） |

**填写方式一：自己填。** 在配置里写：

```json
"fw_limits": {"risk_per_trade": <你的值>, "max_open_risk": <你的值>, "corr_threshold": null, "max_hold_days": null}
```

**填写方式二：让 agent 按导入的策略推导（`fwresearch limits`）。** 风险偏好仍要你给一个数：可接受的最大回撤（权益百分比）。

1. 用测量配置回测（让限制不起作用，测出策略本身的表现；`research/limits-measure.json` 不是建议值）：
   `freqtrade backtesting -c <你的配置> -c research/limits-measure.json --strategy <策略> --timerange <尽量长的区间> --export trades`
2. 推导：`python -m fwresearch limits --backtest <结果 zip> --max-dd-pct <你的可接受最大回撤> --out user_data/fw_limits.candidate.json`
3. 工具输出：同时持仓峰值、止损距离分布、实际杠杆、持仓时长、最大回撤（R）、最长连亏，以及候选 `fw_limits`：
   - 单笔风险 = 你的最大回撤 ÷ 回测最大回撤（R）；
   - 总在险风险 = 单笔风险 × 同时持仓峰值；
   - 最长持仓 = 回测最长一笔向上取整；
   - 相关性保持关闭。
4. agent 只写候选文件（另附 `.report.json`）。合并进配置前由你审核，并用候选值重新回测；实盘配置只能由你修改。

标签：
- 实测项是“经数据验证（本次回测样本）”，样本外没有保证；
- 历史最大回撤是下限，未来可能更大，工具不另加安全系数；
- 没给 `--max-dd-pct` 时不推导单笔风险。

参考：MartinLukPullback 在 OKX 五个币、2026-08-01 至 12-03 的测量回测（经数据验证，仅此样本）：

| 指标 | 实测值 |
|---|---|
| 交易笔数 | 224 |
| 最大回撤 | 36.95R |
| 最长连亏 | 19 笔 |
| 同时持仓峰值 | 5 笔 |
| 止损距离中位数 | 1.45% |
| 实际逐仓杠杆 | 中位 17 倍、最高 35 倍 |
| 最长持仓 | 16.1 天 |

v2.24 的默认值就是按这份样本、你设定的 15% 最大回撤推导的：单笔风险 0.406%，总在险风险 2.03%（单笔 × 持仓峰值 5）。

同一样本上的对比（样本内，参数就是用这段数据推导的，结果偏乐观；经数据验证，仅此样本）：

| 设置 | 收益 | 最大回撤（权益） |
|---|---|---|
| 默认值，弹性风险关闭 | +12.32% | 11.11% |
| 默认值，弹性风险开启 | +6.02% | 10.13% |

在这段样本里，弹性风险只把最大回撤降低了约 1 个百分点，收益却减半：回撤后风险调小，回升阶段赚得也少。是否开启由你决定（`"fw_risk_scaling": {"enabled": false}` 关闭）。

**杠杆风险（持仓数不限时，多笔合计的名义价值可以超过权益）。** 单笔名义价值 ≤ 1 倍权益，但合计没有上限（v2.23 按你的选择）。以下是模型推断，未经本框架数据验证：
- **强平**：逐仓杠杆按“强平距离 ≥ 3 倍止损距离”选，MartinLukPullback 实测最高 35 倍；止损单没挂上或跳空越过止损时，可能直接强平，亏掉这笔的全部保证金；
- **资金费率**：名义价值越大，资金费绝对值越大，极端行情下资金费可能远高于定仓时的预留；
- **滑点**：多笔同时止损时成交更差，测量回测的成本假设偏乐观；
- **跳空**：周末、交易所维护、美股永续开盘时价格可能越过止损，亏损超过 1R；
- **流动性**：小币合约深度浅，平仓冲击大，交易所可能临时限制为只减仓；
- **极端行情**：同涨同跌时多笔同时亏损，合计亏损由总在险风险封顶的前提是止损都按价成交，极端行情下这个前提不成立。

## 5. 接入你的策略（3 步）

1. **写规格**：填 `docs/STRATEGY_TEMPLATE.md`，包括适用市场、入场信号、止损、仓位、离场、失效条件和对应的想法 id。
2. **改策略**：编辑 `user_data/strategies/MyStrategy.py`（或在默认的 `MartinLukPullback.py` 基础上改）。
   - 设置 `timeframe`。
   - 在 `populate_entry_trend()` 里写 `enter_long = 1`（做多）或 `enter_short = 1`（做空）和 `fw_stop`（绝对止损价：多单在下方、空单在上方），按需写 `fw_entry_cap`（最差可接受的入场价）和 `fw_entry_price`（挂单价，只在 `fw_entry.mode = limit` 时使用）。允许的方向在配置里设（第 4 节）。
   - 按需实现 `take_profit_legs()`（分批止盈）和 `strategy_exit()`（策略自己的离场）。
   - **删掉 `is_template = True`**；改了类名就同步修改配置里的 `"strategy"`。
   - 换了策略后重新确认第 4 节的交易条件（可以用 `fwresearch limits` 按新策略推导）。
3. **验证**：依次运行 `pytest -q` → `s03ft research g0`（前视偏差检查）→ 研究矩阵 → 统计检验（第 6 节）。

接口说明在 `docs/FRAMEWORK.md`，可参考 `examples/strategies/SmaCrossExample.py` 的写法。

## 6. 从想法到上线的完整流程

```
登记想法 → 筛因子 → 写成策略 → G0 偏差检查 → 组合回测 + 研究矩阵 → 统计检验 → 你批准 → dry-run ≥ 4 周 → 你关闭 dry_run（小额）
 lab idea   lab factors          research g0    research portfolio/run  lab stats/matrix  idea move   s03-freqtrade
```

```bash
# ① 登记想法：假设、机制、证伪条件三项必填；回测之前登记样本外起点（只能登记一次）
s03ft lab idea add --title "…" --hypothesis "…" --mechanism "…" --falsification "…" --source human
s03ft lab idea holdout --id I-… --start 2025-06-01

# ② 筛因子（5 个币，跨币种比较；只有 alive / reversed 且 FDR 显著才算候选）
s03ft lab factors --tf 1d --horizon 3

# ③ 写成策略后：偏差检查 + 组合回测（主证据）+ 研究矩阵（诊断；逐笔 R 另存 research/results/trades/）
s03ft research g0 --timerange 20250101-
s03ft events build --out research/events_history.json --history   # 回测用的历史事件
s03ft research portfolio --all --idea I-… --trials base,stop_floor,fill_exit --timerange 20220101-   # 共享余额；base + 压力方案 + 候选方案（PBO 用）
s03ft research plan --idea I-… --pairs BTC,ETH,SOL,BNB,HYPE --years 2023-2025 --variants base,stop_floor,fill_exit,cost2x,delay1   # 诊断：按币、按年拆解
s03ft research run --job BTC-2024-base             # 对 research/jobs.json 里每一格执行
s03ft research aggregate                           # 只汇总清单里、当前版本、成功的任务

# ④ 上线判定（唯一入口）：组合回测 + 策略声明的全部压力方案 + 登记的样本外段 + PBO（组合回测候选，只用开发区间）
s03ft research verdict --idea I-…
s03ft lab matrix --idea I-…                        # 诊断：PBO、各方案对比

# ⑤ 批准（只能由你在终端执行；s03ft 会拒绝 --by human）
python -m fwresearch idea move --id I-… --to approved --reason "已审阅报告" --by human --approver <你的名字>
```

之后按 `deploy/README.md` 的上线前演练运行 dry-run 至少 4 周（G8），再由你决定是否关闭 dry_run（G9）。

## 7. 可选：接入 Vibe-Trading 找想法

[Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) 提供大模型研究、多智能体讨论、读网页 / 文档和 478 个因子。本框架通过一个白名单代理（`mcp-guard`）把它接给 OpenClaw 研究 agent：

- 只放行 26 个研究工具；交易、连接器、写文件类工具一律拒绝；
- 不传任何交易所密钥；
- 每次调用写审计日志。

```bash
sudo bash deploy/install.sh --with-vibe-trading    # 另建 /opt/s03/vt-venv（约 1.1 GB），安装 0.1.18 并自动运行自检
sudo editor /etc/s03/vibe-trading.env              # 只填大模型配置（多智能体讨论需要；因子库和行情不需要）

s03ft lab vt-check                                 # 自检：版本、因子库桥接、MCP 握手、白名单、拒绝交易工具、密钥过滤
VT_PYTHON=/opt/s03/vt-venv/bin/python s03ft lab factors --zoo all   # 内置 55 个 + Vibe-Trading 408 个因子
```

然后在 OpenClaw 配置里把 `mcp.servers["vibe-trading"].enabled` 改为 `true`，运行 `openclaw mcp probe vibe-trading`，应显示 26 个工具。
完整的验证记录（哪些配置因实测而修改）见 `docs/RESEARCH_LAB.md` 的“安装验证记录”。

Vibe-Trading 只用于找想法和粗筛。它的回测按“下一根开盘调仓”成交、不模拟止损单；它的加密行情是 OKX 现货、按 UTC+8 切日。所以上线证据一律以 freqtrade 回测为准。

### 推荐的新闻 API

| 来源 | 接入方式 | 费用 / 密钥 | 本框架里的用途 |
|---|---|---|---|
| [方程式新闻 EQN](https://eqn.news/api-docs) | REST `https://api.eqn.news/public/v1/news`（`coin`、`channel`、`before` 翻页）、WebSocket、RSS、MCP | 免费、不需要密钥；按 IP 限速（全部公开接口合计每 10 秒 30 次） | **已接入（v2.22）**：事件触发扫描（WebSocket 推送 + REST 每 5 秒兜底）；中英文快讯与交易所公告，带币种标签；有 `tradfi`、`binance`、`hl`（Hyperliquid）等频道，适合美股永续与 Hyperliquid。正文为自动抓取和机器翻译，可能不准确 |
| [BlockBeats](https://www.theblockbeats.info/) | REST（见 `docs/RESEARCH_LAB.md`） | 付费会员、需要 API Key（只放在 `/etc/s03/blockbeats.env`） | 已接入：每 5 分钟周期采集的来源之一，另有 ETF 资金流、稳定币、持仓量等研究数据 |
| [Odaily](https://www.odaily.news/) | 公开快讯接口 | 免费 | 已接入：每 5 分钟周期采集的来源之一，历史可回填到 2018 年 |

EQN 的 WebSocket 只推送主频道；币安公告、韩所、Hyperliquid、TradFi 等频道靠 REST 轮询（`channel=all`）。EQN 没有公开的使用条款，是否允许自动交易用途未知。

### 新闻辅助交易（v2.22）

v2.21 及以前新闻只用来拦截新开仓；v2.22 起新闻也是交给策略的**信号数据**，例如某 DeFi 项目被盗时做空它的代币。

| 环节 | 做法 |
|---|---|
| 采集 | 周期：Odaily + BlockBeats 每 5 分钟（`s03-news.timer`，写 `news_blocks.json`）。事件触发：EQN WebSocket 推送 + REST 每 5 秒兜底（`s03-news-eqn` 常驻服务，写 `news_events.json`，收到即写，每 30 秒心跳） |
| 分类 | 类别 → 方向倾向：被盗、下架、执法、暂停提现、脱锚、宕机、大额解锁 = 利空；上新 = 利好。归属两种：`rule`（规则，币种必须是主语，只认 BTC / ETH / SOL / BNB / HYPE 和交易所）；`tag`（EQN 币种标签 + 同一句里的风险词，覆盖 DeFi 项目代币；主流币、稳定币不按标签归属，一条标了 3 个以上币不归属）。规则与时长全部是示例值 |
| 给策略的数据 | 策略声明 `uses_news = True`，框架给数据框加 `news_bias`（-1 / +1 / 0）、`news_category`、`news_event_id`、`news_attribution`、`news_age_s`、`news_venue_risk`。做不做、做哪个方向、止损放哪由策略决定；要按事件下单时把 `news_event_id` 写进 `fw_news_ev` 列 |
| 立即评估 | 框架每轮循环（约 5 秒）检查事件文件；出现新事件就让相关交易对本轮重新跑信号，不等下一根 K 线。dry-run 实测：事件写入到下单约 3.4 秒 |
| 守卫（按方向） | 利空只拦做多、放行做空；利好只拦做空；交易所级事件拦该交易所的全部新开仓。文件 30 分钟不更新就忽略（不卡住交易），监控告警（EQN 文件 2 分钟） |
| 新闻单的限制 | 同一事件在同一交易对只开一次；事件收到超过 300 秒、或新闻自带发布时间早于 900 秒，不算新事件（示例值）。止损、仓位、杠杆、总风险等检查与其他信号完全一样 |
| 上线门槛 | dry-run 和官方模拟盘可以真实下新闻单；**实盘默认不下单，只写影子账本** `user_data/news_shadow.jsonl`（`fw_news.live_orders = false`）。研究判定通过后由你改成 `true` |
| 研究 | 回测用事件历史：`python -m fwresearch news history --archive <存档> --out research/news_events_history.json`，再设 `S03_NEWS_EVENTS_HISTORY`；没有历史或覆盖不全时，判定最多“证据不足”。影子账本复盘：`python -m fwresearch news shadow --ledger user_data/news_shadow.jsonl --datadir <K 线目录>` |

示例策略 `examples/strategies/NewsEventExample.py`：被盗 / 脱锚 / 下架做空，只用来验证接口能跑通，不代表有正期望。

新闻交易的特有风险（模型推断，未经本框架数据验证）：
- 新闻发出时价格多半已经反应，最差入场价（`fw_entry_cap`）会拒绝追价；
- 标签归属可能出错（把损失币种或相关币种当成出事的币）；
- 小币合约流动性差、点差大、可能临时下架或被交易所限制只减仓；
- 做空遇到资金费率飙升或轧空；
- 被盗后资金追回、项目方回购等消息会让价格快速反弹。

### 宏观事件守卫并入新闻（v2.25）

以前宏观事件（CPI、非农、议息等）按官方日历拦截，日历文件缺失或过期时**拒绝一切新开仓**。v2.25 起改为：**快讯确认了才拦截，且不是必要条件**。

| 项 | 现在 |
|---|---|
| 触发 | Odaily / BlockBeats（每 5 分钟）和 EQN（实时）的快讯里出现美国宏观数据或美联储事件，并且：①预告里写了发布时间（“将于北京时间今晚 21:30 公布 CPI”“今晚关注：21:30 美国 CPI；次日凌晨 3:00 FOMC 利率决议”“US CPI will be released at 8:30 a.m. ET”），或 ②已经公布（“美国 11 月 CPI 同比上涨 2.7%，预期 2.8%”“美联储宣布维持利率不变”） |
| 类别 | CPI、PPI、非农 / 失业率、FOMC / 利率决议、PCE、GDP、鲍威尔讲话（只认美国数据与美联储） |
| 拦截 | 发布时间前 120 分钟到后 60 分钟，所有币、两个方向都不开新仓（`fw_news.macro_before_min` / `macro_after_min`，示例值）；“已公布”的快讯按快讯时间算，即公布后 60 分钟内不开仓。先预告、后公布的同一事件合并为一个 |
| 不拦的情况 | 没有相关快讯、预告里解析不出时间、新闻文件过期时都不拦（宁可漏，不乱拦），不会因此卡住交易 |
| 关闭 | `"fw_news": {"macro_guard": false}` |
| 给策略的数据 | `uses_news` 策略多一列 `news_macro`（1 = 在宏观发布窗口内） |
| 官方日历 | 改为可选，默认关闭。要恢复旧行为（日历时间前后不开仓、日历不可用时拒绝入场），设环境变量 `S03_EVENT_CALENDAR_GUARD=1` |
| 回测 | 用新闻事件历史（`S03_NEWS_EVENTS_HISTORY`）里的宏观事件；没有历史时，回测里没有这个守卫（结果附提示，不算数据缺口） |

美股永续等资产类别的个股事件（财报等，`fw_asset_classes.*.events_file`）不变，仍按类别配置处理。

实测（Odaily 2026-11-29 至 12-05 的 1500 条快讯，经数据验证，仅此样本）：
- 只识别出 1 个事件：12-04 13:30 UTC 美国 11 月非农（“失业率录得 6.4%，前值 6.70%，预期 6.60%”），拦截 13:30–14:30；
- 同一周约 60 条讨论美联储、加息概率、非农评论的快讯都没有触发（概率、预测、“公布前”、几小时后的回顾报道都已排除）；
- 这一周 Odaily 没有带具体时间的预告，所以非农**公布前**没有拦截。旧的官方日历会在 11:30–13:30 拦截。这是“快讯确认后才拦”的代价。

规则限制（模型推断）：
- 关键词规则会漏掉写法特殊的预告；
- 时间表达只认北京时间和美东 / UTC 钟点，没写日期时取最近的下一次；
- 需要公布前也拦截时，可以同时开启官方日历（`S03_EVENT_CALENDAR_GUARD=1`）。

### 新闻周期采集：Odaily + BlockBeats（v2.5）

两件事。一是**重大事件**：v2.22 起按方向守卫并作为信号数据（见上一节）；守卫文件 30 分钟不更新就失效，不会卡住交易。二是**存档与历史回填**：作为候选因子去检验。框架不用新闻情绪自动调整仓位、杠杆或进出场。

两个来源同时接入，都是必需来源：Odaily 免费，历史可回填到 2018 年；BlockBeats 付费会员，另有 ETF 资金流、稳定币、持仓量等数据。一家某轮失败时守卫状态为 `degraded`，另一家的封禁照常生效并告警。v2.5 起事件规则**只看正文、不看标题**（逐句判断）；在调规则时没看过的 7 个月数据上，封禁时间占比最高 3.6%，但命中里误报占多数。实测对比、规则说明和偏差见 `docs/RESEARCH_LAB.md` 的“新闻来源：BlockBeats 与 Odaily”。

**上线前先回放**：用 `news backfill` 补历史，再用 `news replay` 看规则在过去会封多久、封的是不是真事件。规则与封禁时长都是示例值。

```bash
sudo bash deploy/install.sh --with-news           # Odaily + BlockBeats 采集与数据快照；--with-blockbeats 另装研究 MCP
sudo editor /etc/s03/blockbeats.env               # 只填 BLOCKBEATS_API_KEY（必填）
s03ft lab news backfill --sources odaily --since 2024-01-01   # 回填历史，再 replay 看误报
s03ft lab news replay --source odaily --since 2024-01-01 --verbose
s03ft status                                      # news_guard 显示 disabled / ok / stale 和当前封禁
```

## 8. 部署到服务器、交给 OpenClaw 运营

```bash
sudo bash deploy/install.sh [--with-vibe-trading]   # 可重复运行；不覆盖已有的密钥与配置
sudo editor /etc/s03/ft-trader.env                  # 填 Binance API Key（不开提现、限制 IP）
openclaw config patch --file /etc/s03/openclaw-templates/openclaw.s03.json5 --dry-run   # 先校验
openclaw config patch --file /etc/s03/openclaw-templates/openclaw.s03.json5             # 再合并
openclaw approvals set --file /etc/s03/openclaw-templates/exec-approvals.s03.json        # 命令白名单
openclaw doctor
sudo systemctl start s03-events s03-ft-gate s03-ft-monitor s03-freqtrade
sudo -u openclaw s03ft doctor
```

细节、4 个 agent 的分工和安全边界见 [`OPENCLAW.md`](OPENCLAW.md) 与 [`deploy/README.md`](deploy/README.md)。
分工原则：**agent 通过 `s03ft` 操作一切，交易决策只由策略完成，上线、恢复、改参数只由你操作。**

## 9. 日常命令速查

| 目的 | 命令 |
|---|---|
| 自检 / 状态 / 每日例行 | `s03ft doctor` / `s03ft status` / `s03ft daily` |
| 启停服务 | `s03ft svc start|stop|restart freqtrade|monitor|gate` |
| 暂停新开仓（恢复只能由你在 FreqUI 或 API 操作） | `s03ft gate pause "原因"` |
| 组合回测 / 研究矩阵 / 偏差检查 | `s03ft research portfolio` / `s03ft research plan|run|aggregate|verify` / `s03ft research g0` |
| 筛因子 / 统计检验 / 想法 | `s03ft lab factors` / `s03ft lab matrix` / `s03ft lab idea list` |
| Vibe-Trading 自检 | `s03ft lab vt-check` |
| 复盘指标 | `s03ft metrics` |
| 跑测试 | `s03ft test` 或 `pytest -q` |

## 10. 常见问题

| 现象 | 原因与处理 |
|---|---|
| `s03ft doctor` 显示“仍是空白模板” | 正常：还没接入策略。接入后删掉 `is_template = True` |
| 下载数据返回 451 或 “restricted location” | 所在地区访问不了 Binance。本地研究用 `S03_FT_CONFIG=user_data/config-test-okx.json`；实盘服务器必须能访问 Binance |
| `lab factors` 报“缺少这些标的的数据：HYPE…” | 先下载：`freqtrade download-data -c $S03_FT_CONFIG --pairs HYPE/USDT:USDT --timeframes 1d --trading-mode futures` |
| 截面样本从 2025-02 才开始 | HYPE 永续 2025-02-21 才在 OKX 上市，跨币种比较只用 5 个币**同时**有数据的日期 |
| 因子显示 `insufficient` | IC 观测太少（截面 < 60、时间序列 < 12 个月）。资金费因子常见：OKX 只能下载约 3 个月资金费率 |
| 所有因子都是 dead | 不到两年的数据、5 个高度相关的币，本来就很难有显著结论。不要为了出结果去调阈值 |
| `lab matrix` 报“没有逐笔文件” | 先 `s03ft research plan` 再 `run --job …`；只读清单里、当前版本、成功的任务（被排除的会列在 stderr） |
| 统计结论总是“证据不足” | 笔数 < 100、没给 `--holdout-start`、缺压力方案或缺 DSR 数据时都会这样，按报告里列出的缺项补齐；不要降低门槛 |
| dry-run 一直不开仓，日志“事件日历不可用” | 实盘默认要求事件日历：先 `systemctl start s03-events`；本地研究副本可设 `S03_EVENTS_REQUIRED=0` |
| 交易以 `fw_invalid_stop:…` 离场 | 成交后止损无效（止损不在成交价的正确一侧——多单不低于、空单不高于成交价——超出上限、风险超预算或没有框架计划）：框架立即离场，原因写在日志 |
| 只有多单（或只有空单） | 看配置的 `fw_trade_direction` 与 `fw_pair_directions`；`s03ft doctor` 会列出当前设置 |
| `s03ft doctor` 提示配置写了 timeframe | 删掉配置里的 `timeframe`：它会覆盖策略周期（v2.5 及以前的配置写死了 1m） |
| 某个币突然不再开某个方向的新仓，日志里有“新闻事件守卫” | 新闻事件守卫（EQN / Odaily / BlockBeats）命中了这个币（利空拦做多、利好拦做空）或交易所的重大事件（时长见 `docs/RESEARCH_LAB.md`）。用 `lab news blocks` 查看原因和到期时间；不要为了恢复交易去改规则 |
| 守卫状态是 `stale` | 采集定时器 30 分钟没有更新（Key 失效、限额或网络）。交易程序已自动忽略守卫，修好采集后自动恢复 |
| `openclaw` 提示 Node 版本不支持 | 2026.10.8 需要 Node ≥ 24.22.1 或 ≥ 26.12.1 |
| `openclaw doctor` 提示沙箱会过滤 MCP 工具 | 用仓库里最新的 `openclaw.s03.json5`：研究 agent 已加 `tools.sandbox.tools.alsoAllow: ["vibe-trading__*"]` |
| `vt-check` 的 `mcp_tools.missing_from_upstream` 不为空 | Vibe-Trading 升级后改了工具名；回到 0.1.18，或同步更新 `fwresearch/mcp_guard.py` 的白名单并重跑测试 |

## 11. 文档地图

| 文档 | 内容 |
|---|---|
| [`AGENTS.md`](AGENTS.md) | 给 AI agent 的操作守则与任务命令 |
| [`OPENCLAW.md`](OPENCLAW.md) | 交给 OpenClaw 运营：组成、4 个 agent、落地步骤、安全边界 |
| [`docs/FRAMEWORK.md`](docs/FRAMEWORK.md) | 框架与策略的分工、`FrameworkStrategy` 接口 |
| [`docs/STRATEGY_TEMPLATE.md`](docs/STRATEGY_TEMPLATE.md) | 策略规格填写模板（含验证门槛 G0–G9） |
| [`docs/RESEARCH_LAB.md`](docs/RESEARCH_LAB.md) | 研究前端：流程、统计检验、因子口径、Vibe-Trading 安装验证记录 |
| [`docs/REFERENCE.md`](docs/REFERENCE.md) | 文件清单、已验证项、监控告警、已知问题 |
| [`docs/manual-freqtrade.md`](docs/manual-freqtrade.md) | 交易流程手册：框架保证与限制、验证门槛、执行与异常处理、版本记录 |
| [`deploy/README.md`](deploy/README.md) | 部署细节与上线前演练 |
| [`fwresearch/NOTICE.md`](fwresearch/NOTICE.md) | 移植代码的来源与许可（Vibe-Trading，MIT） |
