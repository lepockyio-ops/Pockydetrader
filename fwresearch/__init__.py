"""fwresearch：框架的研究前端（找想法、筛因子、统计检验）。

与具体策略、具体交易所无关，hyper-trader 与 Pockydetrader 两个模板共用同一份代码。
只依赖 numpy / pandas / 标准库；不联网、不读密钥、不下单。

  python -m fwresearch factors ...     筛因子：内置因子库算 IC / IR，分 alive / reversed / dead
  python -m fwresearch stats ...       统计检验：逐笔 R 的 Bootstrap 区间、符号翻转检验、Monte Carlo 排列、滚动分段
  python -m fwresearch matrix ...      研究矩阵的多方案检验：Deflated Sharpe（按尝试次数折扣）与 PBO（过拟合概率）
  python -m fwresearch idea ...        想法登记簿：假设 → 筛因子 → 回测 → 统计检验 → 人工批准写进策略规格
  python -m fwresearch news ...        新闻（Odaily，可加 EQN）：采集存档、事件守卫、历史回填、守卫回放、每日汇总、自检

部分统计代码移植自 Vibe-Trading（MIT），见 NOTICE.md。
v2.41（用户决定 2026-12-11）：删除 Vibe-Trading 桥接 / 自检 / MCP 白名单代理（mcp-guard）和 BlockBeats 接口；
blockbeats.py 改名为 news_rules.py（各来源共用的分类与守卫规则）。
"""
__version__ = "1.4.0"
