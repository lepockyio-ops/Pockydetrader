# Pockydetrader 参考手册（文件、已验证项、监控、已知问题）

快速上手见仓库根目录的 `README.md`；给 AI agent 的守则见 `AGENTS.md`；OpenClaw 落地见 `OPENCLAW.md`。

## 文件

| 路径 | 作用 |
| --- | --- |
| `user_data/strategies/framework_base.py` | **框架基类** `FrameworkStrategy`：止损护栏、仓位、杠杆、入场前检查、交易所端止损、分批、最长持有、Protections |
| `user_data/strategies/MyStrategy.py` | **空白策略模板**（默认） |
| `examples/strategies/SmaCrossExample.py` | 示例策略（只用于验证框架） |
| `docs/STRATEGY_TEMPLATE.md`、`docs/FRAMEWORK.md` | 策略规格填写模板、框架说明 |
| `user_data/config.json` | Binance 期货、逐仓、5 个交易对（含 HYPE）、持仓数不限（v2.23）、`fw_limits` 必填、交易所端市价止损、dry_run、`"strategy"`（默认 MartinLukPullback） |
| `user_data/config-private.example.json` | 密钥与 API 服务器模板（本地调试用） |
| `user_data/config-test-okx.json` | OKX 配置：本地试跑、或所在地区访问不了 Binance 时下载数据 / 回测用 |
| `monitor/` | 行情监控与告警、白名单代理、复盘指标 |
| `research/matrix.py` | 研究矩阵（策略名读配置或 `FW_STRATEGY`） |
| `s03ft/` | 给 OpenClaw agent 的统一命令行 |
| `deploy/` | 一键部署、systemd、sudoers、4 个 agent 的工作区与技能 |
| `user_data/strategies/fw_news.py`、`fwresearch/news_events.py`、`fwresearch/eqn.py` | 新闻事件（v2.22）：给策略的数据列与按方向守卫、事件分类与事件文件、EQN 事件触发扫描 |
| `user_data/strategies/MartinLukPullback.py` | **默认策略**（v2.23）：趋势回踩代理，未经验证 |
| `user_data/strategies/fw_regime.py`、`fw_selection.py` | 行情状态（市场级 + 单币级两级趋势，v2.35 / v2.39）、选股 / 选币（v2.39，默认关闭） |
| `user_data/strategies/FwRouter.py`、`fw_router.py` | 策略路由（v2.40）：按行情状态在一个机器人里切换子策略 |
| `user_data/strategies/MartinLukML05.py` | ML05 复现（5 分钟，未经验证，见 `docs/ML05_REPLICATION.md`） |
| `s03ft/testnet_ops.py` | 官方模拟盘交易对体检与只读对账（v2.26） |
| `fwresearch/limits.py`、`research/limits-measure.json` | 按回测推导交易限制（v2.23）；测量配置不是建议值 |
| `examples/strategies/NewsEventExample.py` | 新闻事件做空示例（只用于验证接口） |
| `fwresearch/` | 研究前端：想法登记簿、因子库与检验、统计检验、新闻规则（与 hyper-trader 共用） |
| `tests/` | 约 280 个测试：框架护栏（随机性质测试）、空白模板、示例策略、freqtrade 实际回测、监控、部署、命令行、研究前端 |

## 测试环境里已验证（v2.7–v2.13，2026-10-30，OKX 永续数据代替 Binance）

| 项目 | 结果 |
| --- | --- |
| 周期 | 回测日志不再出现 “Override strategy 'timeframe'”；入场都在 15 分钟 K 线开盘时刻 |
| 示例策略回测（SOL、BTC，2026-10-05 至 10-26） | 9 笔；成交后止损距离 0.82%–1.70%（v2.5 被配置改成 1m 时为 7 笔、0.72%–0.98%） |
| 组合回测 `research portfolio --all`（同一区间） | base、cost2x、delay1 三个方案都成功运行；base 8 笔；上线判定为“不通过”（压力方案期望 R ≤ 0），并记录了“没有历史事件文件”的数据缺口 |
| v2.8 研究流程（同一区间，示例策略 SmaCrossExample） | `portfolio --all` 三个方案的运行记录都带实验标识与开始时间；数据缺口查出 ETH、BNB、HYPE 没有 15m K 线；`delay1` 通过 `S03_RESEARCH_OVERRIDES` 生效（结果与 base 不同）；研究矩阵 `stop_floor` 与 base 结果不同；在回测之后登记的样本外起点被判为“不是事先登记”；只有约 1 个月数据时 PBO 算不出 → 列为“无法判定” |
| v2.9 研究流程（同一区间） | 没带 `--idea` 的组合回测被拒；样本外在第一次回测前登记，判定的登记核对通过；组合回测与矩阵共 8 次运行自动记入登记簿，识别为 2 个参数组合；基准结果与 v2.8 相同（8 笔，−185.19 USDT），说明止损穿越处理没有改变正常交易 |
| v2.10 研究流程（同一区间） | `portfolio --all --trials base,stop_floor` 四个方案都成功；基准结果仍为 8 笔、−185.19 USDT；PBO 的候选来自组合回测，开发区间只含样本外起点之前的 7 笔（第 8 笔被排除）；只有 3 周数据，PBO 算不出 → 列为“无法判定”；8 笔的风险来源都是 `stop_loss_abs` |
| v2.11 研究流程（同一区间） | base、cost2x、stop_floor 共 32 笔，R 的分母全部来自回测时的初始风险记录（`recorded`），未知 0 笔；基准结果仍为 8 笔、−185.19 USDT |
| v2.12 研究流程（同一区间） | `portfolio-verify --variant base` 与 `verify --job SOL-2026-base` 都报告“完整复现”（成交哈希、结果哈希、版本一致，未知 R 0 笔）；登记簿行号：样本外登记第 1 行、第一次回测第 2 行；手填离散度 0.01 小于自动值，未采用 |
| v2.20（默认 auto） | 同一区间：示例策略（信号写 taker）11 笔，与 v2.19 taker 相同；信号改写 limit 9 笔，与锁定 limit 相同 |
| v2.19（挂单入场） | OKX 数据 2026-10-05—10-26，BTC + SOL，示例策略：taker 11 笔、maker 11 笔（回测没有订单簿，与 taker 相同）、limit 9 笔、limit + fillthru 5 笔；limit 模式挂满 30 分钟按 max_wait 撤单；maker 模式以 OKX 模拟配置启动并读到订单簿 |
| v2.17（官方模拟盘扩展） | OKX、Bitget、Gate 测试配置：freqtrade 启动并运行（dry_run 覆盖，不带凭据），接口只指向模拟环境；关掉切换开关 / 改回实盘地址时拒绝启动；Bybit 只做离线核对（403） |
| v2.16（官方模拟盘） | Hyperliquid 测试网配置：freqtrade 启动并运行（用 dry_run 覆盖，不带凭据），接口只指向测试网；附加配置改回主网地址时拒绝启动；Binance 配置只核对了接口主机（451） |
| v2.15（模拟端口） | OKX 配置 2026-10-01—11-20：43 笔（股票永续 9 笔，全部在 NYSE 时段缓冲内）；Hyperliquid 配置 2026-10-05—11-20：23 笔（xyz 股票永续 10 笔，全部在时段内）；两套配置都能以模拟盘启动并运行；Binance 配置只做了校验 |
| v2.14（同一区间，资产类别） | 把 BTC 声明成 `us_equity`（NYSE 常规时段、开收盘 15 分钟缓冲、长假前平仓）：BTC 3 笔入场全部在 NYSE 时段缓冲内，2 笔在周末前以 `fw_session_gap` 平仓；未声明的 SOL 不受影响（9 笔，含美股休市时段的入场） |
| v2.13（freqtrade 2026.11，同一区间） | 示例策略多空都做：base 10 笔（多 8、空 2），多单结果与 v2.12 相同（8 笔、−185.19 USDT）；止损离场的空单约 −1.03R；`fw_trade_direction` 设为 long / short 时只出现对应方向；10 笔的初始风险都有记录，`portfolio-verify` 完整复现 |
| 框架保证的故障测试 | `tests/test_framework_guarantees.py`：用 freqtrade 自己的 `LocalTrade` / `Order` 对象覆盖挂单、部分成交、撤单后绑定、风险预算、日历失效、回调出错等情形 |

示例结果只说明框架能跑通，不说明示例策略有效。

## 行情监控与告警

```bash
cp monitor/monitor.example.toml monitor/monitor.toml
export FT_API_USER=... FT_API_PASS=...          # freqtrade api_server 账号，只给监控进程
python monitor/run_monitor.py alerts            # Binance WebSocket 盯盘，按阈值告警；不消耗 LLM token
python monitor/run_monitor.py gate              # OpenClaw 白名单代理（127.0.0.1:8765）：GET /status、POST /pause
```

- 告警核心 `monitor/alerts_core.py` 与 Hyperliquid 版 `s03/alerts/core.py` 是同一份代码。
- 告警只在触发时交给 OpenClaw（官方 webhook `/hooks/agent`），每小时最多 6 次（示例值），critical 不占额度。
- OpenClaw 唯一能做的动作是经代理调用 freqtrade 的 `/stopentry`（只停新开仓）。它拿不到 freqtrade API 账号和交易所密钥。
- `[openclaw] enabled` 默认为 false；打开前设置 `OPENCLAW_HOOKS_TOKEN` 和 `OPENCLAW_GATE_TOKEN`。
- 未测：测试环境连不上 Binance，WebSocket 地址（`/market/stream`）和 REST 预热需在你本机确认；
  dry-run 下 freqtrade 是否在 `/status` 的 orders 里显示模拟止损单也要确认，否则把 `require_exchange_stop` 设为 false。

## MartinLukPullback 审查结论（2026-12，基于你的交接文档与 Binance Demo 的 44 笔 dry-run）

| 结论 | 标签 |
|---|---|
| 44 笔 dry-run 交易都能用当前信号代码逐笔复现（信号逻辑与运行版本一致） | 数据证实 |
| 运行期间有 3 次重启（11-08 16:46、11-10 13:05、11-28 18:07 JST）；框架基类在 11-20 被替换，前后不是同一版本 | 数据证实 |
| 期间 BTC 下跌 21.3%；止损保护（StoplossGuard）锁定开仓约 50% 的时间，样本被保护机制大幅截断 | 数据证实 |
| dry-run 的止损成交价偏乐观（按止损价成交，没有滑点）；第 4 笔是“幻影止损”（dry-run 判定止损但行情未必能成交） | 数据证实 |
| 44 笔不足以判断策略有稳定优势；胜率、盈亏比与市场方向的关系不能当作因果 | 现有资料无法判断 |
| 2026-08-01 至 12-03 OKX 五个币的测量回测：224 笔，最大回撤 36.95R，最长连亏 19 笔（见 README 第 5 节） | 数据证实（仅此样本） |

v2.23 把它设为默认策略只是方便运行；它没有通过本框架的研究判定（G1–G8），实盘前必须先过研究流程。

### 可选模式（v2.34，默认关闭）

两个配置开关都默认关闭，不改变现有 dry-run / 实盘行为。回测时叠加一份只含开关的配置文件，就能和不叠加的结果对比。每打开一种组合都是一次新的研究尝试，要登记。阈值全部是示例值，未经数据验证。

| 开关 | 取值 | 作用 |
|---|---|---|
| `"luk_exit": {"mode": ...}` | `V0`（默认）/ `V1` / `V2` / `V3` | V0：现行 3R 全部平仓。V1–V3：+3R 卖出 15%；卖出成交后价格回到开仓价就全部离场（用 `strategy_exit` 模拟保本，交易所端止损仍是原始止损）；剩余仓位在**卖出之后**出现的日线收盘跌破（空单：站上）跟踪线时离场。V1 跟踪日线 EMA9，V2 跟踪 EMA21，V3 在第一次检查时固定：最近 10 根日线中 ≥ 8 根收在 EMA9 同侧用 EMA9，否则用 EMA21 |
| `"luk_entry": {"mode": ...}` | `proxy`（默认）/ `daily_pullback` | `daily_pullback` 只换日线背景：多单要求 20 天内最高收盘比 20 天前高 ≥ 15%、距最高收盘 3–7 天、日线最低价 ≤ EMA9 × 1.005、收盘 ≥ EMA21 × 0.99、EMA21 比 5 天前高且在 EMA50 之上；空单镜像（距最低收盘 2–4 天）。1h 触发、止损、最差入场价都不变。标签为 `luk_dpb_long` / `luk_dpb_short` |

已知限制：
- 保本是在 1h K 线上判定的市价离场，不是交易所挂单，所以成交价可能差于开仓价。
- V1–V3 不再有 3R 目标。没到 3R 的交易只会在止损处离场，或者在框架的最长持有天数到期时离场（MartinLukPullback 默认不设最长持有天数）。
- `daily_pullback` 还没有实现规格里的 AVWAP、成交量条件和跨币种强度排名。

## 选股 / 选币过滤 `fw_selection`（v2.35 起，v2.39 并入框架，默认关闭）

来源：知识库 `knowledge/strategy-dev/martin_luk/ML05`（Martin Luk 访谈与直播字幕）。代码在 `user_data/strategies/fw_selection.py`。
v2.39 起是框架能力：配置键 `fw_selection`（原 `luk_selection`，旧键启动报错提示改名），由框架在 `advise_entry()` 里、策略信号之后对**所有**策略统一调用，
策略不用自己调用。MartinLukML05 默认打开，其他策略默认关闭。**未经验证**：规则是他原话的机械化近似，阈值全部是示例值。打开后每一组参数都是一次新的研究尝试，要登记。

| 规则（`rules` 里的名字） | 做多 | 做空 | 默认值（示例值） |
|---|---|---|---|
| `liquidity` | 过去 20 根已收盘日线的日成交额中位数，在同类别里排前 `top_pct`% | 同左 | 前 50%；`min_quote_volume` 不设 |
| `trend` | 单币趋势分桶 = 领先（日线 收盘 > EMA50 > EMA150） | 分桶 = 落后（收盘 < EMA50 < EMA150） | 均线周期取 `fw_regime.asset`（50 / 150）；v2.39 起 `fw_selection.trend` 参数取消 |
| `potent` | 过去 15 天出现过强势日：涨幅在同类别前 10%、成交额 ≥ 前 20 日均值 × 1.5、收盘在 EMA50 上方 | 镜像：大跌日、收盘在 EMA50 下方 | 15 天、10%、1.5 倍 |
| `extension` | 价格 ≤ 上一根日线 EMA9 ×（1 + 0.5 × ADR） | 价格 ≥ EMA9 ×（1 − 0.5 × ADR） | EMA9、0.5 |
| `stop_cap` | 止损距离 ≤ min(0.5 × 20 日 ADR, 3%) | 同左 | 0.5、3% |
| `breadth` | 同类别 Leading 占比 ≥ 30% | 同类别 Lagging 占比 ≥ 30% | 0.3 / 0.3 |
| `priority` | 写 `fw_priority` = 流动性排名分 + 30 日相对强度排名分；名额不够时框架按它分配 | 相对强度取反 | 30 天 |

- **两级趋势（v2.39）：** 市场级是 `fw_regime` 的 `regime`（加密货币看 BTC 日线 EMA50 + ADX），单币级是 `fw_regime.asset` 的 `regime_asset`（1 领先 / 0 中性 / -1 落后）。两级定义都在 `fw_regime.py`。不论 `fw_selection` 开不开，每笔入场计划都记开仓时的单币分桶 `a=`（l / n / g / ? 未知），复盘按“分桶 × 方向”拆分（`s03ft metrics` 的 `by_asset`、组合回测结果的 `by_asset`）。分桶只记录，不拦信号；拦信号的是 `fw_selection` 的 `trend` 规则。
- **股票与加密同一套规则：** 排名、强势日、广度只在同一资产类别（`position_class`）内部比较。`classes: ["crypto"]` 表示只过滤加密货币。
- 同类别能分类的交易对少于 `min_universe`（默认 5）时，横截面规则（liquidity、potent、breadth）判为不通过。之前回测用的 OKX 美股合约只有 5 个，正好在下限上。
- 美股合约用的是**合约自己的**成交额和价格，不是标的股票的（缺美股日线数据源）。
- **防前视：** 日线指标只用滚动窗口，横截面排名逐日计算；D 日的值从与 D 日日线同时收盘的那根小时 K 线开始可用（与 `merge_informative_pair` 相同）。有测试。
- **数据要求：** EMA150 需要约 150 根日线才有值，没有值时不开仓。回测起点前至少要有 150 天日线（建议 200 天）。例如 Hyperliquid 数据若从 2026-05-10 开始，到 2026-10-07 之前不会有任何信号；日线可以单独往前多下载（`--timeframes 1d --timerange 20250101-`）。
- **没有实现：** 自身交易反馈降档（会改弹性风险，属于用户设定）、板块 / 主题（缺板块分类数据）、标的股票成交额。
- 冻结交易对列表仍有幸存者偏差（已下架的币不在名单里），横截面排名也受影响。

回测对比（叠加示例配置）：

```
freqtrade backtesting -c $S03_FT_CONFIG -c user_data/pairs/<配置名>.static.json -c examples/configs/fw_selection_on.json \
  --strategy MartinLukPullback --timeframe 1h --timerange <起点>-
```

## 策略路由 `FwRouter`（v2.40，2026-12-11）

用户设定：震荡一套策略、趋势一套策略；震荡策略还没准备好，第一版只在趋势槽位挂 MartinLukPullback，震荡槽位空置。

| 项 | 规则 |
|---|---|
| 配置 | `fw_router`：`{槽位: 子策略类名或 null}`，默认 `{"trend": "MartinLukPullback", "range": null}`；状态 → 槽位照旧写在 `fw_regime.slots`。示例叠加配置 `examples/configs/router_trend_only.json` |
| 子策略 | `user_data/strategies/<类名>.py` 里的同名类，继承 `FrameworkStrategy`；类属性 `regime_slot` 必须与挂的槽位同名；`timeframe` 必须与路由相同（第一版不做跨周期） |
| 指标 | 每个子策略用自己的 `advise_indicators`（含 `@informative` 日线）在原始数据上算，列名加前缀 `fwr_<槽位>__`，互不覆盖 |
| 入场 | 每根 K 线按当时的状态找槽位，只取那个子策略的信号（`enter_*`、`fw_stop`、`fw_entry_cap`、`fw_priority` 等）；入场计划记子策略类名 `k=`。状态未知：只挂一个子策略时交给它（再按 `fw_regime.unknown`），挂了多个时不开新仓 |
| 离场 | `strategy_exit`、`take_profit_legs` 交回开仓的子策略（按 `k=`；v2.40 以前开的仓在只挂一个子策略时交给它）；子策略的 `populate_exit_trend` 信号只作用于它自己开的仓。止损、总开关、最长持有等由框架统一处理 |
| 风险与名额 | 同一个机器人统一计算；单笔风险、总在险风险、弹性风险用主策略（第一个挂了策略的槽位）的默认值，配置 `fw_limits` / `fw_risk_scaling` 照常覆盖。子策略风险参数不同时启动告警 |
| 选股 | `fw_selection` 由路由调用一次，按配置（默认关闭）；子策略自己的默认开关（MartinLukML05 默认打开）在路由下不生效 |
| 版本快照 | 代码哈希包括路由和全部子策略文件、`fw_regime.py`、`fw_selection.py`、`fw_router.py`；参数快照加入 `fw_regime`、`fw_selection`、`fw_router` |

一致性核验（已核验事实）：OKX 永续 BTC / ETH / SOL，1h，2025-06-01 至 2026-12-11，叠加 `router_trend_only.json`，`--strategy FwRouter` 与 `--strategy MartinLukPullback` 的 420 笔交易逐笔相同（开平时间、盈亏、离场原因；入场标签只多 `k=`）。这是代码一致性检查，不是策略有效性的证据。

## freqtrade 2026.11 适配记录（2026-12-06）

对比 2026.10 与 2026.11 的安装包（37 个文件有改动；GitHub 发布说明在本环境读取失败，以下来自代码对比，已核验）：

| 改动 | 对本框架的影响 |
|---|---|
| 依赖要求 pandas ≥ 3.0（原 ≥ 2.2） | 本框架已在 pandas 3.0.5 上运行，无需改动 |
| Hyperliquid：只减仓订单被较小持仓截断时，按实际持仓修正成交数量（ccxt 会报成整单） | 有利：Hyperliquid 止损单、减仓单的成交数量更准确 |
| 回测：合约模式下钱包快照计入持仓浮动盈亏 | 回测报告的回撤口径可能变化；MartinLukPullback 同一区间实测不变（10.13% / 11.11%） |
| 价格取整（price_to_precision）重写为按最小价格单位的字符串运算 | 止损价、挂单价取整方式变化；测试与回测结果一致 |
| K 线时间列统一为毫秒精度（`as_unit("ms")`） | 框架按时间戳比较，不受影响 |
| 强制平仓（RPC force exit）撤入场单的逻辑简化 | 框架不调用 forceexit |
| RemotePairList 的本地文件必须在 user_data 目录内 | 框架不用 RemotePairList |
| producer / consumer 可接收完整数据框（`request_full_dataframe`）；webhook 新消息类型 | 框架不用 |
| 不支持 Interactive Brokers 的说明 | 无关 |

框架依赖的内部行为（重新评估用的私有属性、`bot_loop_start` 在 `analyze` 之前、实盘价格夹取、交易所端止损时跳过本地止损检查）都未改动，
由 `tests/test_freqtrade_internals.py` 核对。升级 freqtrade 时先跑这组测试。

## 美股合约：休市开仓与财报日历（v2.30，2026-12-08）

**交易所代码核对（已核验事实，2026-12-08 读公开接口）**：OKX 股票永续 247 个（`instCategory` = 3，例如 `AAPL-USDT-SWAP`）；
Bitget `isRwa` = YES 的 450 个（例如 `TSLAUSDT`，含 PAXG、XAUT 等商品）；Hyperliquid `xyz` 部署方 153 个（例如 `xyz:TSLA`）。
基础代码与美股代码一致，财报可以直接按代码匹配。Binance 本环境返回 451，未核验（来源方观点：`contractType` 含 TRADIFI）。

**财报日历来源**：`api.nasdaq.com/api/calendar/earnings?date=YYYY-MM-DD`，无需 Key（已核验事实）。
- 未来日期给出盘前 / 盘后；历史日期全部是 `time-not-supplied`（已核验：2025-01-30、2026-10-28）。
- 没有公开文档、限频与使用条款（未知）。
- 回测用的是最终日期，公司当时是否已公布日期未知（可能有轻微前视）。v2.31 起服务每天存快照，积累后用
  `s03ft equity-events pit` 合成按当时可见的历史，可以消除这项前视；快照开始之前的区间仍只能用最终日期。

**用户设定（2026-12-08 确认）**：休市可开仓、单笔风险 × 0.5；财报前 24 小时到后 1 小时不开新仓、财报前平仓（窗口长度是示例值）；
时间未知按 08:00 与 16:00 美东两个时间都算。

**实测（单一窗口，不构成证据）**：OKX 5 个股票合约 + 5 个加密货币，2026-10-01 至 11-20，MartinLukPullback，钱包 10000 USDT：

| 方案 | 全部笔数 / 盈亏 | 股票笔数 / 盈亏 | 休市入场 | 最大回撤 |
|---|---|---|---|---|
| 休市不开仓（旧规则） | 105 / +802.9 | 23 / +187.9 | 0 | 6.14% |
| 休市可开、风险 × 0.5 | 127 / +851.3 | 46 / +330.4 | 25 笔，+208.8，仓位中位数 58 vs 108 | 6.04% |
| 再加财报日历 | 128 / +848.5 | 46 / +191.8 | — | 6.39% |

股票合约只有约 7 周、46 笔，盈亏差异在噪声范围内（模型推断）。休市入场的风险在于开盘跳空越过止损，
这个窗口里没有观察到大的跳空，不能据此判断休市开仓更好。

**v2.31 审查修复后同一窗口实测**（单一窗口，不构成证据）：

| 方案 | 全部笔数 / 盈亏 | 股票笔数 / 盈亏 | 休市入场 | 最大回撤 |
|---|---|---|---|---|
| v2.31，不接财报 | 128 / +857.2 | 46 / +228.6 | 25 笔，+127.4，仓位中位数 27.9 | 6.08% |
| v2.31，接财报（最终日期） | 128 / +745.1 | 46 / +55.4 | 25 笔，+104.2 | 6.54% |

休市仓位因 3% 跳空下限再缩小约一半；股票合约 46 笔的盈亏差异仍在噪声范围内（模型推断）。

**v2.29 审查遗留项的处理（v2.31）**：
- 总开关取价：改为一次批量请求、不重试（交易所出故障时主循环最多等一次请求超时）。
- 名额预检查：只排除与仓位无关、注定被拒的信号（方向、止损护栏、时段、财报、新闻）；净敞口、相关性等依赖仓位的检查仍会占名额。
- 冻结列表按当前成交额选币：不改。已下架或当时活跃、现在不活跃的币不在样本里（幸存者偏差：做多偏乐观、做空偏悲观）；
  全量历史成交额（含已下架）从交易所公开接口拿不到（未知能否获取）。研究结果里写为提示，不算缺口。

**已知缺口**：
- 杠杆 ETF（如 AMDL）、指数（SPY、QQQ）没有自己的财报，要用 `event_aliases` 手动映射。
- 拆股、分红、指数调整没有接入。
- 休市时合约价格来自交易所自己的指数或预言机，各交易所规则不同（未逐家核验）。


- **部分成交（部分修复，v2.7–v2.8）**：入场单部分成交、仍挂着时，交易所上没有止损。框架会撤掉剩余部分，撤单完成后立即挂止损。
  **未解决的情形**：已成交部分低于最小下单额时 freqtrade 拒绝撤单，或交易所没确认撤单，单子会一直挂着、已成交部分没有止损，freqtrade 也不能对它下离场单。
  v2.8 起这期间拒绝一切新开仓；v2.9 起在 `bot_loop_start` 每轮检查（不受 3 分钟超时分支影响），超过 60 秒（示例值）记 ERROR，监控进程从 `/status` 发 critical 告警 `entry_partial_stuck`，需要人工在交易所处理。见 `docs/FRAMEWORK.md`。
- **freqtrade 2026.11 的变化（v2.13 升级时核对；发布于 2026-10-30）**：**需要 Python ≥ 3.12**（不再支持 3.11；`install.sh` 会检查，旧的 3.11 虚拟环境要删掉重建）。策略的超参数改为按实例保存（要用 `self.<参数>.value` 读取；本框架与示例策略不用超参数）；没有写交易模式时回测默认现货（本模板的配置都写了 `futures`）；Binance / OKX 合约启用盘口 WebSocket。OKX 启动时（回测也一样）会读一次全部永续的行情快照来换算杠杆档位，需要联网；
  freqtrade 的同步请求不读系统代理和证书设置时会失败（本机专属附加配置里给 `ccxt_config` 加 `"requests_trust_env": true`，并设置
  `REQUESTS_CA_BUNDLE`；只在需要代理的机器上，不进仓库）。没有成交的交易 `close_profit` 由 0 改为空值（框架止损保护已按此处理）；
  custom data 的键改为不区分大小写的精确匹配；回测的最小 / 最大下单额按杠杆计算。回测缓存仍不含框架基类，研究脚本与测试一律 `--cache none`。
- **新闻辅助交易（v2.22）的限制**：
  - 立即重新评估依赖 freqtrade 私有属性 `_IStrategy__last_candle_seen_per_pair`（2026.10、2026.11 已核对）；freqtrade 改名后会退化为“等下一根 K 线”，不会报错。
  - 事件文件只靠修改时间判断新鲜度；EQN 两条通道都失败时文件仍会心跳（`ok = false`），框架照常读已有事件，监控只在文件停更时告警。
  - 标签归属（tag）没有经过回放验证误报率；分类规则（`news_rules.py`，原 BlockBeats 规则）在 1 周快讯和 6 个历史事件上人工调整过，有过拟合风险。
  - 回填历史的收到时间就是发布时间，删除的快讯不在里面；回测新闻信号偏乐观（另加 60 秒延迟只是部分修正）。
  - 影子账本复盘不扣成本、不考虑成交与流动性，只是描述。
- **外部审计 v2.20（v2.21 已修）**：
  - H1 重启后 STOPPED：`config.json`、`ft-api.json` 没写 `initial_state`，freqtrade 默认 STOPPED（`freqtradebot.py:164-165`），只报心跳不跑交易循环。
    已改为 `paused` 并加 `bot_stopped` 告警。注意：运行中的 MartinLukPullback（Binance Demo 配置）同样没写 `initial_state`，需要你在那套配置里自行补上。
  - H2 价格夹取：实盘 `get_valid_price` 夹到 ±2%（`freqtradebot.py:2829-2836`），回测只夹到 K 线高低（`backtesting.py:1043-1061`）。已加计划边界核对。
    审计说“成交得更多”不准确：夹过的价格（例如做多挂卖一 × 0.98）通常要回落才成交；但入场条件被违反、回测与实盘分叉成立。
  - H3 止损单缺失：`create_stoploss_order` 遇 `ExchangeError` 只记日志（`freqtradebot.py:1623-1635`），实盘开着交易所端止损时不做本地止损检查
    （`interface.py:1651-1653`）。已改为核对 `open_sl_orders` 并在缺失 60 秒后离场。限制：交易所故障时市价离场同样可能失败，freqtrade 每轮重试。
  - M1 回测撮合粒度：已默认 `--timeframe-detail 1m`；代价是回测更慢、需要 1 分钟数据。
  - M2 挂单压力：研究层原本已强制（`matrix.strategy_requirements` + 判定读运行清单），缺口是只看研究配置；现在同时看实盘配置。
  - M3 总开关：已加，可选、默认关闭。自动全部平仓可能在最差价位成交，是否启用、阈值多少由你决定。
  - Low：新闻守卫失效改为监控告警（框架仍放行）；maker 无订单簿改为拒绝入场；定仓权益不含浮动盈亏未改（偏差受 1.5% 总风险上限约束，
    另乘 `tradable_balance_ratio` 0.99）；数值精度未改。
- **默认开放所有入场方式（v2.20）**：`fw_entry.mode` 默认 auto，策略逐个信号选；所有配置的 `unfilledtimeout.entry` 改为 60 分钟（硬上限），
  直接成交单 3 分钟未成交改由框架的 `check_entry_timeout` 撤单。风险（模型推断）：如果框架的撤单回调失效，直接成交单最多会挂到 60 分钟才由 freqtrade 撤掉
  （回调本身出错时按撤单处理，已有测试）。
- **阶段挂单止盈止损（v2.20 核对，未实现）**——已核验（freqtrade 2026.11 源码）：
  - 每笔交易同一时刻只能有一张入场或离场挂单：`freqtradebot.py` 里 “TODO Remove to allow mul open orders”，下新单前 `handle_similar_open_order` 会撤掉价格或数量不同的旧单；
  - 止损单只有一张（`create_stoploss_order` 按整笔仓位）；下离场单时 `cancel_stoploss_on_exchange(allow_nonblocking=True)`，
    本模板用到的六家合约 `stoploss_blocks_assets = False`，所以挂着离场单时交易所止损单保留；
  - 部分离场用 `adjust_trade_position` 返回负数；限价离场价由 `custom_exit_price` 决定。
  - 结论：能做到“止盈分段依次挂限价减仓单（同一时刻一段）+ 每段成交后用 `custom_stoploss` 上移止损（例如保本）”；做不到“多段止盈同时挂在交易所”和“多张分段止损单”。
    现在的分批止盈是价格到达 R 倍数后市价减仓，止损不随阶段移动。
- **挂单入场（v2.19 新增）**：
  - 已核验（2026-12-03，freqtrade 2026.11 源码与本环境实测）：`order_time_in_force` 含 PO 的只有 Binance、Bybit、Bitget（OKX、Hyperliquid 只有 GTC，Gate 是 GTC / IOC）；
    freqtrade 回测会逐根 K 线调用 `check_entry_timeout`，框架的 `max_wait` 撤单在回测里生效；limit 模式的成交价不差于挂单价（按价格精度取整后最多差一个最小变动单位）；
    maker 模式能以 OKX 模拟配置启动并读到订单簿。
  - 回测的局限：K 线碰到挂单价就算成交（没有排队）；maker 模式在回测里等于 taker（没有订单簿）；只用一个手续费率；`fillthru` 把挂单价挪 0.1 个百分点近似“要穿过才成交”，
    但成交价也随之更优 0.1%，结果仍略偏乐观（模型推断）。
  - 实盘风险：挂单更容易部分成交（框架会撤剩余，实际仓位经常比计划小）；挂单在价格快速反向时容易成交（逆向选择）；挂单期间占用总风险预算和持仓名额。
  - 未验证：maker / limit 模式在实盘或官方模拟盘的下单与撤单（没有凭据）。
- **全市场交易对（v2.18 新增）**：
  - 已核验（2026-12-03）：OKX 模拟配置过滤后 103 个交易对（含 TSLA、NVDA、AAPL、SPY、QQQ，不含 XAU、TENCENT、ANTHROPIC）；Hyperliquid 54 个；
    OKX 模拟盘 144 个、Bitget 模拟盘 35 个（含 AAPL、TSLA、NVDA、GOOGL）、Gate 测试网 57 个、Hyperliquid 测试网 175 个；
    Bitget 的股票等合约 `isRwa = YES`（BTC 为 NO），OKX instCategory 3 里混有港股、韩股、日股、A 股和未上市公司（ANTHROPIC、OPENAI、SPCX 等）。
  - 模型推断：`DEFAULT_TRADFI_EXCLUDE` 按代码判断上市地，可能漏掉新上架的非美股，也可能误伤同名的加密货币（例如名单里的 ANT、ECHO 若是加密货币代码，
    这些币也会被排除）。用 `s03ft sim pairs` 看实际列表，必要时改 `exclude` 和 `pair_blacklist`。
  - 风险：小币种滑点大、止损跳空多；流动性阈值是示例值；`maint_margin_est` 没写的币按 2.5% 估计（比多数小币的真实档位宽松或接近，上线前要核对）；
    相关性检查要为每个交易对拉日线，交易对多时启动和刷新更慢、请求更多；回测用的是现在的交易对列表（幸存者偏差）。
  - 未验证：Binance、Bybit 的全市场列表（本环境 451 / 403）。
- **官方模拟盘：Bitget / Bybit / Gate / OKX（v2.17 新增；v2.41 删除 Bitget / Bybit / Gate，下面是当时的记录）**：
  - 已核验（2026-12-03，本环境）：Gate 旧测试网域名 `fx-api-testnet.gateio.ws` 返回 502，新域名 `api-testnet.gateapi.io` 可用，五个币的 USDT 永续都在，
    价格接近实盘但不同；OKX 模拟盘（带 `x-simulated-trading: 1`）永续 194 个、没有 HYPE；按配置建的 ccxt 对象签名后，OKX 请求带 `x-simulated-trading: 1`、
    Bitget 请求带 `PAPTRADING: 1`；OKX、Bitget、Gate 配置都能让 freqtrade 启动，去掉切换开关或改回实盘地址时拒绝启动；Bybit 返回 403（地区限制），只做了离线核对。
  - 来源方观点（用户提供的文档要点；本次文档页面因权限提示超时未能直接读取）：Bitget 切到 Demo 模式单独建 Demo API Key，REST 同域名加请求头
    `paptrading: 1`，WebSocket 换 `wspap.bitget.com`；Bybit 独立 Demo 账户和 Key，REST `api-demo.bybit.com`，私有 WS `stream-demo.bybit.com`，订单只保留 7 天，
    少数接口不支持；Gate 只有 TestNet，Key 在「Futures TestNet APIKeys」页签单独建，官方 SDK 默认仍指向旧域名；OKX 切 Demo Trading 建专门 Key，REST 同域名加
    `x-simulated-trading: 1`，WebSocket 换 `wspap.okx.com:8443`，不支持充提。
  - ccxt 4.5.95：Bybit `enable_demo_trading` 换到 `api-demo`（freqtrade 原生支持 `demo_trading`）；OKX `set_sandbox_mode` 加请求头；Bitget `sandboxMode` 在签名时加头
    （ccxt 注释说明不再使用旧的 SUSDT-FUTURES 产品类型）；Gate `set_sandbox_mode` 的 REST 地址已是新域名，但 ccxt.pro 的部分 WebSocket 测试网地址仍是旧域名——所以一律关闭 WebSocket。
  - freqtrade 2026.11 不认 OKX、Bitget、Gate 的模拟盘开关，本模板通过 `ccxt_config`（选项、请求头、地址）切换；freqtrade 自身的功能（杠杆档位、资金费）是否都在模拟盘可用未验证。
  - 未验证：四家的下单、止损单、撤单（没有凭据）；Bybit 的任何调用。
- **交易所官方模拟盘（v2.16 新增）**：
  - 已核验（2026-12-03，本环境）：Hyperliquid 测试网公开接口可用，BTC、ETH、SOL、BNB、HYPE 都在交易，价格与主网不同（独立市场），没有 xyz 美股市场；
    freqtrade 用测试网配置建出的 ccxt 对象只指向 `api.hyperliquid-testnet.xyz`、`sandboxMode = true`；Binance 配置建出的对象只指向 demo / 测试网主机；
    用附加配置把 Hyperliquid 地址改回主网时，框架守卫让 freqtrade 拒绝启动。
  - 来源方观点：Binance 文档 USDⓈ-M 测试环境 REST 为 `https://demo-fapi.binance.com`、WebSocket 为 `wss://demo-fstream.binance.com`；
    Demo Trading 的 API Key 在开启 Demo Trading 后于 API 管理创建（Binance FAQ；文档没有明说这种 Key 只能用于 demo-fapi，这是推断）；
    Hyperliquid 测试网领币要求地址在主网存过款，每次 1,000 测试 USDC；API 钱包只用于签名，文档建议不复用 API 钱包地址。
  - freqtrade 2026.11 把 Binance 的 `supports_demo_trading` 设为 false，理由是 Demo Trading “是独立的市场，不是模拟的实盘市场”；本模板用 `_ft_has_params`
    打开。ccxt 4.5.95 的 Binance demo WebSocket 合约地址是 `fstream.binancefuture.com`（与 Binance 文档的 demo-fstream 不一致），所以官方模拟盘一律关闭 WebSocket。
  - 未验证：Binance Demo Trading 的任何调用（本环境 HTTP 451）；两个交易所的下单、止损单、撤单（没有凭据，按约束也不代为创建）。上线前先跑 `s03ft testnet check --online`，再小仓位观察日志。
  - 风险：Hyperliquid 的签名需要私钥。只用测试网 API 钱包的私钥；如果误填主钱包私钥，即使守卫阻止了主网下单，私钥本身仍以明文存放在本机文件里。
- **模拟盘与回测的交易所端口（v2.15 新增）**：
  - 已核验（2026-11-21，本环境）：Hyperliquid 公开接口可用，HIP-3 xyz 市场有 123 个在交易（股票、指数、商品、外汇），`XYZ-TSLA/USDC:USDC` 最高 20 倍、USDC 保证金；
    资金费每小时一条；OKX 永续 `instCategory` 1 = 加密货币 304 个、3 = 股票 233 个、4 = 商品 9 个，股票永续资金费 8 小时一次；
    data.binance.vision 上有 TSLAUSDT 的 15m 历史 K 线；OKX 与 Hyperliquid 的配置都能回测并以模拟盘启动。
  - 未验证：Binance 配置（API 返回 451，只做了配置校验和档位表核对）。
  - Hyperliquid（来源方观点，Hyperliquid 文档）：K 线只提供最近 5000 根；HIP-3 由质押 50 万 HYPE 的部署方创建，预言机价格、杠杆上限由部署方设定，
    部署方可以 `haltTrading`（撤掉全部挂单、按标记价结算全部仓位），验证者可以罚没恶意部署方。这意味着 HIP-3 股票永续的价格不一定贴近标的、可能被强制结算，风险高于交易所自营合约（模型推断）。
  - freqtrade 对 Hyperliquid：不支持 `download-data`，交易所端止损只能是限价单（行情跳过限价时可能不成交，框架的 `fw_stop_crossed` 会市价离场兜底），
    不按杠杆档位计算（`uses_leverage_tiers: False`）。
  - OKX 股票永续里有 `ANTHROPIC` 这类未上市公司的合约，没有交易所交易时段可言，不要放进 `us_equity`（NYSE 日历不适用）；不声明时框架会拒绝入场。
  - 模拟盘按订单簿价格模拟成交，不模拟排队、部分成交和滑点；回测不模拟美股休市期间的价格冻结和开盘跳空。
- **美股永续（v2.14 新增，未在实盘或 Binance 数据上验证）**：
  - 已核验：freqtrade 2026.11 自带的 Binance 杠杆档位表里有 TSLA、NVDA、AAPL、MSFT、GOOGL、AMZN、META、COIN、MSTR、HOOD、QQQ、SPY、XAU、XAG 等 `/USDT:USDT` 合约
    （首档例：TSLA 25 倍、维持保证金率 2%；NVDA 50 倍、1%）；NYSE 2026–2028 休市与提前收盘日与 ICE 公告一致。
  - 来源方观点（二手资料，本环境访问 Binance API 返回 451，未直接核验）：合约 `contractType` 为 `TRADIFI_PERPETUAL`；股票类资金费 8 小时一次；
    休市期间指数停在最后值，标记价格按 EWMA 平滑（出自 Binance 金属合约公告，股票合约是否相同未核验）；需要 KYC 并签署 TradFi 协议，美国等地区不可用。
  - 风险：周一开盘、财报、拆股后跳空可以直接越过止损（交易所端止损按标记价触发，跳空时成交价可能远差于止损，实际亏损可以超过 1R）；
    休市期间合约仍在交易、价格由资金和情绪决定，开盘后会被拉回指数；没有股息（除息日价格下跳，合约不补偿）；历史只从 2026 年 1 月开始，样本很短；
    维持保证金估计按 `_default` 2.5%（比首档保守），上线前用交易所档位表核对；流动性和盘口深度远低于 BTC。
  - 默认设置（示例值）：开盘、收盘各 15 分钟不新开仓；事件前 24 小时、后 1 小时不新开仓；默认不强制隔夜 / 周末平仓（要不要由你决定，建议先在回测里对比）。
  - 回测只按日历和个股事件文件过滤，不模拟休市期间的指数冻结与开盘跳空的成交价，结果会偏乐观。
- **空单（v2.13 新增，未在实盘验证）**：强平距离多空用同一近似；资金费预留多空相同；Binance 空单的交易所端止损类型与触发价沿用多单配置
  （`stoploss_price_type: mark`），上线前要在 dry-run 中确认空单止损单按预期挂出。
- **候选证据、复核与复盘口径（v2.12 已修）**：v2.11 候选有未知 R 时手填 Sharpe 离散度就能让判定通过；`verify` 只比对成交哈希；
  复盘缺数据库记录时按默认参数推算并与有记录的交易混算；登记顺序用时间戳比较（时钟精度可能相同）；指纹路径在 Windows 上用反斜杠。
  现在候选风险完整性是独立一项、手填值不能替代；复核比较最终 R；复盘只用记录、估算单列；顺序用登记簿行号；指纹路径统一为正斜杠。
- **R 未知的交易（v2.11 已修）**：v2.10 的风险模块对算不出初始风险的交易返回“未知”，统计层却直接删掉，亏损可以不留痕迹地消失、判定仍“通过”。
  现在逐层清点，任何一笔未知最多“证据不足”。研究端的分母改用回测时框架记下的初始风险（`risk.jsonl`），复盘端读 freqtrade 数据库；
  事后推算改为使用策略实际的止损上下限。PBO 周网格不再漏掉开头的交易；版本指纹补上风险模块。
- **R 的口径与框架止损类离场（v2.10 已修）**：v2.9 用 `stop_loss_abs` 算 R，`fw_stop_crossed` 离场时它还是兜底价，−2R 算成约 −0.2R；研究端用下单数量、
  复盘端用成交数量。现在三条链路共用 `monitor/trade_risk.py`。`fw_stop_crossed`、`fw_invalid_stop:*` 也计入 `stopslip` 压力和框架止损保护。
- **监控读取失败（v2.10 已修）**：v2.9 读不到 `/status` 时传空列表，部分成交和缺止损的计时都被清零；现在读不到时保留计时，连续 60 秒发 `ft_status_stale` 告警。
- **价格已穿过止损（v2.9 已修）**：成交后首次设置止损时价格已跌破框架止损，v2.8 的 `custom_stoploss` 返回 0 被 freqtrade 丢弃，引擎止损停在兜底价（10 倍杠杆约 −9.9%）。现在立即以 `fw_stop_crossed` 市价离场，监控把这类离场标为 critical。
- **监控 `stop_missing` 误报（v2.9 已修）**：v2.8 把数量为 0 的挂单（带兜底止损价）当成“有持仓缺止损”，普通挂单超过 20 秒也会告警；现在跳过挂单，部分成交卡住的单子单独告警。
- **挂单风险（v2.7–v2.8 已修）**：v2.6 挂单风险按 0 计算（freqtrade 挂单期间 `amount = 0`），v2.7 改为按下单数量；v2.8 起止损用下单时实际生效的止损（floor 模式已抬到下限），与定仓一致。
- **研究流程（v2.7–v2.8 已修）**：上线判定只有 `research verdict` 一个入口；必需压力方案由策略声明；样本外起点须事先登记（早于回测开始）、落在回测区间之内、按入场时间归属；
  只采用同一实验（版本指纹、策略、时间段、交易对、必需方案）的运行，缺哈希、清单过期一律不采用；上线判定要求 PBO；失败或中途出错的组合回测不会留下可用的旧结果；
  数据缺口检查起点、终点与区间内部断档；研究方案的参数优先于策略的 `framework_params`，与 base 相同的方案不运行。见 `docs/RESEARCH_LAB.md`。
- **`enter_tag` 被框架占用**：每笔交易的标记都不同，freqtrade 回测报告、FreqUI 里按入场标记分组会失效。复盘指标（`s03ft metrics`）按 `u=` 之后的策略标记分组。
- **止损绑定（v2.6 已修）**：v2.5 及以前在成交时重新寻找“最近一次信号”，挂单期间出现新信号、成交价更优或重启后，止损可能换成别的或缺失（只剩 −99% 兜底）；按计划入场价检查护栏，成交后距离可能低于下限。现在计划随订单保存，成交后按成交价校验，不合格立即离场，见 `docs/FRAMEWORK.md`。
- **复盘 R 的口径（v2.0 修正）**：R 用 `stop_loss_abs` 计算。v1.x 用的是 `initial_stop_loss_abs`（兜底的 −99% 止损），会把 R 算得过小；v2.0 已改正。
- **维持保证金率**：杠杆公式用的是 `framework_base.FW_DEFAULTS` 里的估计值，上线前用 Binance 的杠杆档位表核对。
- **资金费率与参考价**只在监控进程里告警，入场前不检查；需要的话在你的策略里加条件。
- **前视偏差**：每个新策略都要跑 `s03ft research g0`（lookahead-analysis + recursive-analysis）。

本代码是研究与流程工具，不构成投资建议，不保证收益。
