# 用 Hermes Agent 运营（默认，v2.43）

`install.sh` 默认安装 Hermes 版（用户决定 2026-12-12）。结构是：**一个主 agent 只调度，4 个角色各由一个子 agent 完成**；
研究和复盘的角色子 agent 还可以再派一层子 agent 并行干活。主 agent 自己不执行命令。OpenClaw 的 4 个独立 agent 仍可用：`install.sh --agent openclaw`，见 `OPENCLAW.md`。

## 子 agent 怎么分（Hermes agent 先读这一节）

```
唤醒（定时器 / 服务故障 / 监控告警 / Pocky 手动）
  └─ 主 agent（profile s03，调度者）：读“任务类型”，读 roles/<角色>.md，delegate_task，汇总回复
       ├─ s03-ops 子 agent        每日例行、服务故障        只能跑 s03ft daily/status/doctor/metrics/svc/job/logs/gate status   不再派生
       ├─ s03-analyst 子 agent    监控告警                  只能跑 s03ft gate status / gate pause                               不再派生
       ├─ s03-research 子 agent   研究（只由 Pocky 发起）    研究副本里的 s03ft research / lab、freqtrade download-data           → 每格回测一个叶子子 agent，最多 4 个并行
       └─ s03-review 子 agent     每周复盘                  只读 inbox、写 drafts，不执行命令                                   → 按类别派最多 4 个阅读叶子子 agent
```

| 文件 | 安装到 | 作用 |
|---|---|---|
| `deploy/hermes/AGENTS.md` | `/srv/s03-agent/AGENTS.md` | 主 agent 的规则：固定流程（读任务类型 → 读角色模板 → delegate_task → 汇总），调度者不动手 |
| `deploy/hermes/roles/<角色>.md` | `/srv/s03-agent/roles/` | 交给子 agent 的 context 全文：本角色能跑的命令、流程、能否再派生 |
| 4 个技能（`deploy/openclaw/workspaces/*/skills/`） | `/usr/local/share/s03/hermes-skills/` | 与 OpenClaw 版同一份；里面的 `sessions_spawn` 在 Hermes 里用 `delegate_task` |
| `deploy/hermes/config.s03.yaml` | `/etc/s03/hermes-templates/`（由你合并进 profile s03 的 config.yaml） | 关掉 web / browser / messaging 等工具；命令黑名单；`delegation`：最多 4 个并行、2 层（主 → 角色 → 叶子） |
| `deploy/bin/s03-hermes-wake` | `/usr/local/lib/s03/` | `hermes -p s03 chat --oneshot`，只开 `terminal,file,delegation,skills,todo`；有 `S03_HERMES_DELIVER` 时用 `hermes send` 发出结果 |
| `deploy/bin/s03-hermes-alerts` + `s03-hermes-alerts.path` | `/usr/local/lib/s03/`、systemd | 监控把告警写进 `/var/lib/s03-agent-alerts`，有新文件就唤醒（任务类型 s03-analyst），每次最多 5 条 |
| `deploy/hermes/systemd/*.service.d/hermes.conf` | systemd drop-in | 每日、每周、服务故障的唤醒改为以 agent 用户运行 `s03-hermes-wake` |

规则、角色模板和技能都由 root 拥有，agent 只读，改不了自己的规则。

## 落地步骤

```bash
# 1. 按 Hermes 官方方式为专用用户（默认 hermes）安装 Hermes；这个用户不要加入 s03trader、sudo、systemd-journal 组
sudo bash deploy/install.sh [--with-news]            # 默认 --agent hermes --agent-user hermes
# 2. 以 hermes 用户：
hermes profile create s03
#    把 /etc/s03/hermes-templates/config.s03.yaml 合并进 profile s03 的 config.yaml，设置模型
hermes -p s03 doctor
# 3. 结果发到哪里：编辑 /etc/s03/hermes.env 的 S03_HERMES_DELIVER（例如 telegram），并按 Hermes 文档配好对应平台
# 4. 告警：/etc/s03/monitor.toml 里 [openclaw] enabled = false，[agent_spool] enabled = true，然后重启 s03-ft-monitor
# 5. 试运行（以 root），看主 agent 是否派了 s03-ops 子 agent、自己没有执行命令：
sudo systemctl start s03-wake-daily.service && journalctl -u s03-wake-daily.service -n 80 --no-pager
```

已经用 OpenClaw 部署的服务器：重跑 `install.sh` 时加 `--agent openclaw`，否则会按 Hermes 安装。

## 和 OpenClaw 版的权限差别

| 项目 | OpenClaw 版（4 个独立 agent） | Hermes 版（主 agent + 角色子 agent） |
|---|---|---|
| 权限分工 | 每个 agent 各自的工具白名单、沙箱、命令审批 | **只有一份权限**：子 agent 继承主 agent 的工具（terminal、file、delegation…），`delegate_task` 不能按任务收窄 |
| 命令限制 | 命令白名单（只允许列出的 `s03ft` 子命令） | Hermes **没有命令白名单**，只有黑名单 `approvals.deny`；角色能跑哪些命令写在 `roles/`，是规则不是权限 |
| 研究的隔离 | 研究 agent 在沙箱里 | 研究在主机上运行，靠“研究副本没有密钥、dry_run = true”和文件权限 |
| 不变的底线 | sudoers（只能启停 3 个服务、跑 2 个任务、看 3 份日志）、读不到 `/etc/s03`、交易所端止损、总开关、`s03ft lab` 拒绝 approved | 相同 |

“一个角色一个子 agent、调度者不动手”让每次运行接触的内容和命令更少，但被提示注入时最坏情况仍和 OpenClaw 版相同（停服务或暂停新开仓，
不能下单、不能改配置），触发条件更少（模型推断）。

## 尚未核实（按你的 Hermes 版本确认）

- `skills.external_dirs` 是否接受绝对路径；profile 的 config.yaml 具体路径（文档只写了 profile 是一个独立的 Hermes 主目录）。
- `max_spawn_depth: 2` + `orchestrator_enabled: true` 时，第 1 层子 agent 能否按预期派生叶子（文档写法如此，未实测）。
- `hermes send --to <目标> "<消息>"` 在你配置的平台上的格式。
- `approvals.deny` 是否按完整命令行匹配；上线前请用 `hermes -p s03 chat` 手动试一条被禁命令。

以上没有在真实 Hermes 上运行过；`tests/test_hermes.py` 只检查唤醒脚本、告警队列、配置片段、角色模板和安装布局。
