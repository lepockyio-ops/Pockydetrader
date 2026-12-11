# MartinLukML05 复现说明（给 agent 用）

- 版本：v2.39（2026-12-11；选股并入框架，配置键改为 `fw_selection`）
- 代码：`user_data/strategies/MartinLukML05.py`（策略）、`user_data/strategies/fw_selection.py`（选股 / 选币，框架统一调用）
- 测试：`tests/test_v239_ml05.py`、`tests/test_v239_fw_selection.py`
- 依据：项目知识库 `knowledge/strategy-dev/martin_luk/ML05_video_subtitles_strategy_and_selection.md`（Martin Luk 访谈与直播字幕的提炼）。下文的“原话”指 ML05 里标为【原话】的内容。
- **性质：** 对他公开说法的机械化近似，不是他本人的系统。没有跑过回测，没有通过研究判定（G1–G8），不能直接上实盘。所有阈值都是**示例值**。

## 1. 每条规则对应的原话

| 步骤 | 代码规则 | 配置 | 对应的原话（ML05 节号） | 近似程度 |
|---|---|---|---|---|
| 选股：流动性 | 20 日成交额中位数在同类别前 50% | `fw_selection.liquidity` | 日成交额 > 5 亿为第一层、1–5 亿为第二层；同主题优先成交额最高（3.2、3.3） | 用相对排名代替美元门槛 |
| 选股：趋势分桶 | 收盘 > EMA50 > EMA150 才做多，反之才做空 | `fw_selection.trend`（周期取 `fw_regime.asset`） | Leading / Lagging 名单的“两条规则”（3.2） | 与原话一致 |
| 选股：强势日 | 近 15 天有过放量大涨（同类前 10%、成交额 ≥ 1.5 倍），空单镜像 | `fw_selection.potent` | Potent 扫描；入名单后等 2–3 周回撤（3.1） | 阈值是示例值 |
| 选股：不追延伸 | 价格 ≤ 日线 EMA9 ×（1 + 0.5 × ADR） | `fw_selection.extension` | 回撤至少回到日线 9 EMA 附近；日线延伸时只回踩小时均线是 12 月亏损的典型（2.2a） | 近似 |
| 选股：广度 | 同类别 Leading 占比 ≥ 30% 才做多，Lagging ≥ 30% 才做空 | `fw_selection.breadth` | 看三个名单里各有多少只（2.6） | 他是主观判断，阈值是示例值 |
| 选股：优先级 | `fw_priority` = 流动性排名 + 30 日相对强度排名 | `fw_selection.priority` | 主题内优先相对强度和成交额最高的（3.5） | 近似 |
| 日线背景 | 上一根日线 EMA9 > EMA21 且 EMA21 比 5 天前高（空单反之） | `luk_ml05.slope_days` | 回撤到“上行”的 9/21 EMA（2.2a） | 近似 |
| 支撑区 | 日线 EMA9、EMA21、近 60 天波段高点锚定的 AVWAP；空单加 EMA50、用波段低点锚定 | `touch_tol`、`undercut_tol`、`avwap_lookback` | 支撑位是 9/21 EMA、AVWAP、前高；空单理想形态是反弹到 50 EMA（2.2a、2.2d） | **AVWAP 锚点他是手动微调的（C3），这里只能用机械规则** |
| 盘中下杀 | 当天（UTC）到目前为止的最低价落在某条支撑线的 −2% 到 +0.5% 之间 | 同上 | 开盘后快速下杀到支撑再收回；先跌破再收回更好（2.2c） | 加密没有开盘，用 UTC 日代替 |
| 触发 | 5 分钟 K 线收盘突破前一根高点且收阳（空单镜像） | `timeframe = "5m"` | 突破前一根 K 线高点；开盘后 15–60 分钟用 5 分钟（2.2c） | 只用 5 分钟，不用 1 分钟和 15 分钟 |
| 止损 | 优先当天最低价；超过 min(0.5 × ADR, 3%) 就用触发 K 线和前一根的最低价；仍太宽不做 | `adr_frac`、`max_stop_pct` | 六到七成用 LOD；太宽用 K 线低点；≤ ADR 一半、最多约 3%（2.3） | 与原话一致 |
| 分批 | +3R、+5R 各卖 15% | `trims` | 3R 或 5R 时卖一部分，每次约 15%（2.5） | 他更常按“1 小时图延伸”卖，这里用 R 倍数代替 |
| 保本 | 第一笔卖出后价格回到开仓价就全部离场 | `breakeven_after_trim` | ML01 文章里的“止损上移到保本”（他本人在访谈里没有细讲） | 框架不允许策略改交易所端止损，用市价离场模拟 |
| 跟踪 | 价格曾到 +1R 后，跌破上一根日线 EMA9 − 0.25 × ADR 就全部离场 | `trail_after_r`、`trail_buf_adr` | 第一次收盘跌破 9 EMA 清仓；看不了收盘时在 9 EMA 下方挂硬止损（2.5） | 用 5 分钟价格判断，不是交易所端止损单 |
| 空单时间 | 空单最多持有 3 天 | `max_short_days` | 空单一般只拿 2–3 天（2.5） | 近似 |
| 仓位 | 框架：单笔风险 ÷ 止损距离，总在险上限，弹性风险 | `fw_limits`、`fw_risk_scaling`（用户设定） | 单笔约 0.5%，仓位 = 风险 ÷ 止损（2.4） | 沿用框架的 0.406%，只能由用户改 |

## 2. 没有复现的部分

| 内容 | 原因 |
|---|---|
| AVWAP 锚点手动微调 | 是看图后的事后拟合，回测无法复现，强行复现会有前视偏差 |
| 周线确认（周线 9/21 EMA、内包周、下破后收回） | 第一版没做，可以作为下一个变体 |
| 按“1 小时图延伸”分批卖出、“对市场有点怀疑就早卖” | 主观判断 |
| 自身交易反馈降档（最近 10 笔 8 笔止损） | 会改弹性风险，属于用户设定 |
| 板块 / 主题（同板块集中上榜、锚定龙头股） | 缺板块分类数据 |
| QQQ vs IWM、锚定龙头股跌破 9 EMA | 加密货币里没有直接对应，只能类比 |
| 1 分钟开盘区间突破、开盘前 15–30 分钟不交易 | 只用了 5 分钟；美股合约的开盘缓冲由框架的资产类别时段负责 |
| 抛物线做多 / 做空、EP、箱体突破 | 他 2025 年后以回撤为主，这里只复现回撤 |
| 200% 以上的保证金敞口 | 框架限制单只名义 ≤ 1 倍权益，不照搬 |

## 3. 和框架规则的交互（必须知道）

- **止损下限：** 框架要求止损距离在 `stop_min_pct`（0.8%）到 `stop_max_pct`（3%）之间，默认 `stop_min_mode = "skip"`，距离小于 0.8% 的信号会被放弃。5 分钟下杀到支撑的当天最低价止损经常小于 0.8%，所以默认设置下会丢掉一部分信号。研究方案 `stop_floor` 会把它们改为 0.8% 止损再入场，两种都应该跑。
- **名额分配：** 同一根 5 分钟 K 线信号多于名额时，按 `fw_priority`（选股的优先级）分配。
- **保本和跟踪都是市价离场：** 交易所端止损始终是原始止损。

## 4. 数据要求

- 5 分钟 K 线（交易时间框架）和日线（背景和选股）。
- 日线要覆盖回测起点前至少 300 天：`startup_candle_count = 300`，freqtrade 回测时会给日线也往前多取 300 根。EMA150 没有值时不开仓。
- **Hyperliquid 的 5 分钟历史：** 公开接口每次最多返回最近约 5000 根 K 线（约 17 天，未在本环境核实）。半年级别的回测需要 OKX、Binance 等能提供更长 5 分钟历史的交易所，或者用自己长期积累的数据。
- 交易对列表要先冻结（`s03ft pairs freeze`），所有方案共用；冻结列表有幸存者偏差（已下架的币不在里面），横截面排名也受影响。

## 5. 复现命令（只回测，不下单）

```bash
# 1. 冻结交易对、下载数据（日线往前多下载 300 天以上）
s03ft pairs freeze --config-file $S03_FT_CONFIG
freqtrade download-data -c $S03_FT_CONFIG -c user_data/pairs/<配置名>.static.json --timeframes 5m --timerange <起点>- --trading-mode futures
freqtrade download-data -c $S03_FT_CONFIG -c user_data/pairs/<配置名>.static.json --timeframes 1d --timerange <起点减 400 天>- --trading-mode futures

# 2. 登记想法和样本外起点（回测之前，只能一次）
s03ft lab idea add ...            # 假设、机制、证伪条件
s03ft lab idea holdout --id <id> --start <日期>

# 3. 回测
freqtrade backtesting -c $S03_FT_CONFIG -c user_data/pairs/<配置名>.static.json \
  --strategy MartinLukML05 --timeframe 5m --timerange <起点>-
# 对比：关掉选股
#   叠加一份 {"fw_selection": {"enabled": false}} 的配置文件
```

改任何阈值都写进配置（`luk_ml05`、`fw_selection`），不要改代码里的默认值；每换一组值都是一次新的尝试，要登记。

## 6. 建议的第一轮对比（看结果前固定）

| 方案 | 改动 |
|---|---|
| A | 默认（选股开、5 分钟触发、+3R/+5R 各 15% + 保本 + EMA9 跟踪） |
| B | 关掉选股（只看入场和离场本身） |
| C | A + 研究方案 `stop_floor`（太紧的止损改为 0.8%） |

报告里分开写：多空各自的笔数和 R、前 10 笔占净 R 的比例、最长连亏、被选股过滤掉的信号数、因止损太近被放弃的信号数。
