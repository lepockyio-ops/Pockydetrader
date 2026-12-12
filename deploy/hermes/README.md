# Hermes 版：一个 agent + 普通子 agent（v2.42，可选）

默认仍是 OpenClaw 的 4 个 agent（见 `OPENCLAW.md`）。这里是另一种运营方式：用 [Hermes Agent](https://hermesagent.com/docs)
只建一个 agent（profile `s03`），每次唤醒时按“任务类型”做对应的工作；复盘、研究这类会读外部内容的工作派给普通子 agent（`delegate_task`）。
用户决定 2026-12-12。

## 和 OpenClaw 版的差别（先看这个）

| 项目 | OpenClaw 版（4 个 agent） | Hermes 版（1 个 agent + 子 agent） |
|---|---|---|
| 权限分工 | 每个 agent 各自的工具白名单、沙箱、命令审批 | **只有一份权限**：主 agent 拥有 terminal、file、delegation，子 agent 继承同样的工具，不能单独收窄（Hermes 文档：子 agent 继承父 agent 的工具集） |
| 命令限制 | 命令白名单（只允许列出的 `s03ft` 子命令） | Hermes **没有命令白名单**，只有黑名单 `approvals.deny`（挡 `freqtrade trade`、forceenter/forceexit、`sudo`、`/etc/s03`、`--by human` 等） |
| 研究的隔离 | 研究 agent 在沙箱里，只碰副本 | 研究在主机上运行，只靠“研究副本没有密钥、dry_run = true”和文件权限 |
| 读外部内容 | 复盘 agent 不能执行命令；运维 agent 连 read 都关掉 | 同一个 agent 既读外部内容、又能停服务和暂停新开仓；规则要求外部内容交给子 agent 读，但这是规则，不是权限边界 |
| 不变的底线 | sudoers（只能启停 3 个服务、跑 2 个任务、看 3 份日志）、读不到 `/etc/s03`、交易所端止损、总开关、`s03ft lab` 拒绝 approved | 相同 |

**后果（模型推断）**：被提示注入时，最坏情况和 OpenClaw 版相同（停服务或暂停新开仓，不能下单、不能改配置），但触发它所需的条件更少
（任何被读到的外部内容都可能影响到有主机执行权限的那个 agent）。

## 组成

| 文件 | 安装到 | 作用 |
|---|---|---|
| `deploy/hermes/AGENTS.md` | `/srv/s03-agent/AGENTS.md`（root 拥有，agent 只读） | 合并后的规则：4 种任务类型各一节，加上子 agent 的用法 |
| 4 个技能（`deploy/openclaw/workspaces/*/skills/`） | `/usr/local/share/s03/hermes-skills/`（root 拥有） | 与 OpenClaw 版同一份；技能里的 `sessions_spawn` 在 Hermes 里用 `delegate_task` |
| `deploy/hermes/config.s03.yaml` | `/etc/s03/hermes-templates/`（由你合并进 profile 的 config.yaml） | 关掉 web / browser / messaging 等工具、命令黑名单、子 agent 最多 4 个并行、只嵌套 1 层 |
| `deploy/bin/s03-hermes-wake` | `/usr/local/lib/s03/` | `hermes -p s03 chat --oneshot`，只开 `terminal,file,delegation,skills,todo`；有 `S03_HERMES_DELIVER` 时用 `hermes send` 发出结果 |
| `deploy/bin/s03-hermes-alerts` + `s03-hermes-alerts.path` | `/usr/local/lib/s03/`、systemd | 监控把告警写进 `/var/lib/s03-agent-alerts`，有新文件就唤醒（任务类型 s03-analyst），每次最多 5 条 |
| `deploy/hermes/systemd/*.service.d/hermes.conf` | systemd drop-in | 把每日、每周、服务故障的唤醒从 OpenClaw webhook 换成 `s03-hermes-wake`（以 agent 用户运行） |

## 落地步骤

```bash
# 1. 按 Hermes 官方方式为一个专用用户（例如 hermes）安装 Hermes；这个用户不要加入 s03trader、sudo、systemd-journal 组
sudo bash deploy/install.sh --agent hermes --agent-user hermes [--with-news]
# 2. 以 hermes 用户：
hermes profile create s03
#    把 /etc/s03/hermes-templates/config.s03.yaml 合并进 profile s03 的 config.yaml，设置模型
hermes -p s03 doctor
# 3. 结果发到哪里：编辑 /etc/s03/hermes.env 的 S03_HERMES_DELIVER（例如 telegram），并按 Hermes 文档配好对应平台
# 4. 告警：/etc/s03/monitor.toml 里 [openclaw] enabled = false，[agent_spool] enabled = true，然后重启 s03-ft-monitor
# 5. 试运行一次（以 root）：
sudo systemctl start s03-wake-daily.service && journalctl -u s03-wake-daily.service -n 50 --no-pager
```

切回 OpenClaw：不带 `--agent` 重跑 `install.sh`，它会移除 Hermes 的 drop-in 和告警队列单元。

## 尚未核实（按你的 Hermes 版本确认）

- `skills.external_dirs` 是否接受绝对路径列表；profile 的 config.yaml 具体路径（文档只写了 profile 是一个独立的 Hermes 主目录）。
- `hermes send --to <目标> "<消息>"` 在你配置的平台上的格式。
- `approvals.deny` 的匹配对象是不是完整命令行（文档写的是 fnmatch、大小写不敏感）；上线前请用 `hermes -p s03 chat` 手动试一条被禁命令。
- 子 agent 是否真的拿不到被 `--toolsets` 排除的工具（文档写的是继承父 agent 已启用的工具集）。

以上没有在真实 Hermes 上运行过；`tests/test_hermes.py` 只检查唤醒脚本、告警队列、配置片段和安装布局。
