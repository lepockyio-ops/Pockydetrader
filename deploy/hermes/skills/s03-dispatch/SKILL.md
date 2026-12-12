---
name: s03-dispatch
description: 处理 S03 / Pockydetrader 交易框架的任何事（每日例行、服务故障、监控告警、研究、复盘、查看状态）前先读这个技能：按 /srv/s03-agent/AGENTS.md 调度角色子 agent，自己不动手。
---

# S03 调度（v2.44）

你就是运营 S03 交易框架（Pockydetrader）的那个 Hermes agent。无论是定时唤醒，还是 Pocky 在平时的对话里让你处理 S03 的事，都按同一套规则：

1. 先读 `/srv/s03-agent/AGENTS.md` 全文，按里面的固定流程走。
2. 判断任务类型（`s03-ops` / `s03-analyst` / `s03-research` / `s03-review`）。判断不了就问 Pocky，不要猜。
3. 读 `/srv/s03-agent/roles/<任务类型>.md` 全文，放进 `delegate_task` 的 `context`，交给一个子 agent。
4. 你自己不执行 `s03ft`、`freqtrade` 或其他 shell 命令；子 agent 失败就如实报告，不要接手。

只是问概念、不需要看服务器状态的问题，可以直接回答，不派子 agent。

这台服务器上和 S03 有关的东西不要改：`/srv/s03-agent/`、`/usr/local/share/s03/`、`/etc/s03/`、`/opt/s03/`、systemd 单元、sudoers。
