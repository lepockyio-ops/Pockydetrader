#!/usr/bin/env bash
# S-03 freqtrade 一键部署（以 root 在你的 Linux 服务器上运行；可重复运行，不会覆盖已有的密钥与配置）。
#
#   sudo bash deploy/install.sh [--agent openclaw|hermes] [--agent-user <用户>] [--with-news] [--prefix /tmp/fakeroot]
#
# 做的事：建用户与目录 → 安装 freqtrade 2026.11 与 s03ft → 生成配置与随机 token（只在文件不存在时）
#        → 安装 systemd、sudoers、小工具 → 放置 agent 的规则、角色模板与技能（默认 Hermes） → enable 定时器 → 自检
# 不做的事：不填交易所 API Key、不启动 freqtrade、不改 dry_run、不修改你的 Hermes / OpenClaw 主配置。
# --with-news：启用新闻采集（Odaily 每 5 分钟；存档 + 按币种的事件守卫，只收紧）和 EQN 事件触发扫描。都不需要密钥。
# v2.41（用户决定 2026-12-11）：删除 --with-vibe-trading 与 --with-blockbeats（Vibe-Trading、BlockBeats 不再接入）。
# --agent hermes（默认，v2.43 起）：Hermes Agent，主 agent 只调度，4 个角色各由一个子 agent 完成；--agent openclaw：OpenClaw 的 4 个独立 agent。
#   唤醒改为 s03-hermes-wake（systemd drop-in），告警走文件队列 /var/lib/s03-agent-alerts；不修改你的 Hermes 主配置，
#   配置片段放在 /etc/s03/hermes-templates/。--agent-user 默认 openclaw / hermes（--openclaw-user 是旧写法，仍可用）。
# --prefix 只用于测试：把所有文件装到一个假根目录，跳过建用户、chown、systemctl、visudo。
set -euo pipefail

OC_USER=""
AGENT="hermes"                                 # v2.43（用户决定 2026-12-12）：默认改为 Hermes；OpenClaw 用 --agent openclaw
PREFIX=""
WITH_NEWS=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --openclaw-user|--agent-user) OC_USER="$2"; shift 2 ;;
    --agent) AGENT="$2"; shift 2 ;;
    --prefix) PREFIX="${2%/}"; shift 2 ;;
    --with-news) WITH_NEWS=1; shift ;;
    --with-vibe-trading|--with-blockbeats) echo "$1 已在 v2.41 删除（Vibe-Trading、BlockBeats 不再接入）"; exit 2 ;;
    *) echo "未知参数：$1"; exit 2 ;;
  esac
done

case "$AGENT" in openclaw|hermes) ;; *) echo "--agent 只能是 openclaw 或 hermes"; exit 2 ;; esac
[[ -n "$OC_USER" ]] || OC_USER="$AGENT"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
R="$PREFIX"                                   # 目标根目录（正式部署为空）
say() { printf '\n== %s\n' "$*"; }
fake() { [[ -n "$PREFIX" ]]; }

if ! fake && [[ $EUID -ne 0 ]]; then echo "请用 root 运行（sudo bash deploy/install.sh）"; exit 1; fi
if ! fake && ! id "$OC_USER" >/dev/null 2>&1; then
  echo "找不到 agent 用户 $OC_USER：请先按 ${AGENT} 官方方式安装，或用 --agent-user 指定"
  [[ $AGENT == hermes ]] && echo "（v2.43 起默认是 Hermes；已经用 OpenClaw 部署的服务器，重跑时加 --agent openclaw）"
  exit 1
fi
OC_HOME="$R/home/$OC_USER"
fake || OC_HOME="$(getent passwd "$OC_USER" | cut -d: -f6)"

rand() { python3 -c 'import secrets;print(secrets.token_urlsafe(36))'; }
own() { fake || chown "$@"; }

say "1/8 系统用户 s03trader"
if ! fake; then id s03trader >/dev/null 2>&1 || useradd --system --home /var/lib/s03-ft --shell /usr/sbin/nologin s03trader; fi

say "2/8 代码与 Python 环境（/opt/s03）"
install -d -m 0755 "$R/opt/s03"
rm -rf "$R/opt/s03/ft-s03.new" && mkdir -p "$R/opt/s03/ft-s03.new"
( cd "$SRC" && tar --exclude='./user_data/data' --exclude='./user_data/backtest_results' --exclude='./user_data/logs' \
    --exclude='./monitor/var' --exclude='./research/results' --exclude='*/__pycache__' --exclude='./.git' \
    --exclude='*.egg-info' -cf - . ) | tar -xf - -C "$R/opt/s03/ft-s03.new"
rm -rf "$R/opt/s03/ft-s03" && mv "$R/opt/s03/ft-s03.new" "$R/opt/s03/ft-s03"
if ! fake; then
  # freqtrade 2026.11 需要 Python ≥ 3.12（不再支持 3.11）。可用 S03_PYTHON=python3.12 指定解释器。
  PY="${S03_PYTHON:-python3}"
  "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' \
    || { echo "需要 Python ≥ 3.12（当前 $("$PY" -V 2>&1)）：安装 python3.12 后用 S03_PYTHON=python3.12 重跑" >&2; exit 1; }
  if [[ -x /opt/s03/venv/bin/python ]] && ! /opt/s03/venv/bin/python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then
    echo "/opt/s03/venv 是 Python < 3.12 建的：先备份后删除这个目录，再重跑 install.sh" >&2; exit 1
  fi
  [[ -x /opt/s03/venv/bin/python ]] || "$PY" -m venv /opt/s03/venv
  /opt/s03/venv/bin/pip install -q --upgrade pip
  /opt/s03/venv/bin/pip install -q -e "/opt/s03/ft-s03[trade]"
  ln -sf /opt/s03/venv/bin/s03ft /usr/local/bin/s03ft
  chown -R root:root /opt/s03 && chmod -R go-w /opt/s03
fi

say "3/8 配置与密钥（/etc/s03；已存在的文件一律不覆盖）"
E="$R/etc/s03"; install -d -m 0755 "$E"
newfile() { [[ ! -e "$1" ]]; }
if newfile "$E/ft-config.json"; then install -m 0644 "$SRC/user_data/config.json" "$E/ft-config.json"; fi
if newfile "$E/ft-api.json"; then
  python3 - "$SRC/deploy/ft-api.json" "$E/ft-api.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8")); d.pop("_说明", None)
json.dump(d, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=2)
PY
  chmod 0644 "$E/ft-api.json"
fi
if newfile "$E/monitor.toml"; then install -m 0644 "$SRC/monitor/monitor.example.toml" "$E/monitor.toml"; fi
if newfile "$E/ft-trader.env"; then
  APIU="s03api"; APIP="$(rand)"
  umask 077
  cat > "$E/ft-trader.env" <<EOF
# 由 install.sh 生成（root 0600）。请填入 Binance API Key（只勾选读取与合约交易，不开提现，限制服务器 IP）。
FREQTRADE__EXCHANGE__KEY=
FREQTRADE__EXCHANGE__SECRET=
FREQTRADE__API_SERVER__USERNAME=$APIU
FREQTRADE__API_SERVER__PASSWORD=$APIP
FREQTRADE__API_SERVER__JWT_SECRET_KEY=$(rand)
FREQTRADE__API_SERVER__WS_TOKEN=$(rand)
EOF
  cat > "$E/ft-monitor.env" <<EOF
# 由 install.sh 生成（root 0600）：与 ft-trader.env 中的 API 账号一致
FT_API_USER=$APIU
FT_API_PASS=$APIP
EOF
  umask 022
fi
if newfile "$E/openclaw-hooks.env"; then
  ( umask 077; printf '# 由 install.sh 生成：把同一个值填进 OpenClaw 配置的 hooks.token\nOPENCLAW_HOOKS_TOKEN=%s\n' "$(rand)" > "$E/openclaw-hooks.env" )
fi
if newfile "$E/openclaw-gate.env"; then
  GT="$(rand)"
  ( umask 077; printf 'OPENCLAW_GATE_TOKEN=%s\n' "$GT" > "$E/openclaw-gate.env" )
  install -d -m 0700 "$E/openclaw"
  ( umask 077; printf '%s\n' "$GT" > "$E/openclaw/gate.token" )
  own "$OC_USER:$OC_USER" "$E/openclaw" "$E/openclaw/gate.token"; chmod 0400 "$E/openclaw/gate.token"
fi
if newfile "$E/heartbeat.env"; then install -m 0600 "$SRC/deploy/env/heartbeat.env.example" "$E/heartbeat.env"; fi
chmod 0600 "$E"/*.env 2>/dev/null || true

say "4/8 工作目录（复盘收件箱、研究副本）"
install -d -m 0750 "$R/srv/s03-review" "$R/srv/s03-research" "$R/srv/s03-research/research/lab"
install -d -m 2750 "$R/srv/s03-review/inbox"
own "$OC_USER:$OC_USER" "$R/srv/s03-review" "$R/srv/s03-research"
own "s03trader:$OC_USER" "$R/srv/s03-review/inbox"
for d in user_data tests monitor research examples s03ft fwresearch pyproject.toml docs; do
  [[ -e "$R/srv/s03-research/$d" ]] || cp -r "$SRC/$d" "$R/srv/s03-research/"
done
rm -rf "$R/srv/s03-research/user_data/data" "$R/srv/s03-research/user_data/config-private.example.json"
fake || chown -R "$OC_USER:$OC_USER" /srv/s03-research

say "5/8 小工具、systemd 服务、sudoers"
install -D -m 0755 "$SRC/deploy/bin/s03-gate"       "$R/usr/local/bin/s03-gate"
for b in s03-hook s03-ft-export s03-heartbeat; do install -D -m 0755 "$SRC/deploy/bin/$b" "$R/usr/local/lib/s03/$b"; done
rm -f "$R/usr/local/lib/s03/s03-vt-mcp" "$R/usr/local/lib/s03/s03-bb-mcp" "$R/usr/local/lib/s03/s03-install-blockbeats-mcp"   # v2.41 删除
install -d "$R/etc/systemd/system" && install -m 0644 "$SRC"/deploy/systemd/* "$R/etc/systemd/system/"
# v2.37：官方事件日历已删除，升级时停用并移除旧的 s03-events 服务（/etc/s03/events.env 与 /var/lib/s03-events/events.json 留给你自己删）
if [[ -e "$R/etc/systemd/system/s03-events.timer" || -e "$R/etc/systemd/system/s03-events.service" ]]; then
  fake || systemctl disable --now s03-events.timer s03-events.service 2>/dev/null || true
  rm -f "$R/etc/systemd/system/s03-events.timer" "$R/etc/systemd/system/s03-events.service"
fi
# v2.41：BlockBeats 数据快照已删除，同样停用并移除 s03-news-data（/etc/s03/blockbeats.env、vibe-trading.env、
#        /opt/s03/vt-venv、/opt/s03/bb-mcp 留给你自己删）
if [[ -e "$R/etc/systemd/system/s03-news-data.timer" || -e "$R/etc/systemd/system/s03-news-data.service" ]]; then
  fake || systemctl disable --now s03-news-data.timer s03-news-data.service 2>/dev/null || true
  rm -f "$R/etc/systemd/system/s03-news-data.timer" "$R/etc/systemd/system/s03-news-data.service"
fi
install -d "$R/etc/sudoers.d"
if fake; then
  install -m 0440 "$SRC/deploy/sudoers/s03-openclaw" "$R/etc/sudoers.d/s03-openclaw"
else
  sed "s/^openclaw ALL=/$OC_USER ALL=/; s/^Defaults:openclaw /Defaults:$OC_USER /" "$SRC/deploy/sudoers/s03-openclaw" > /tmp/s03-sudoers.$$
  visudo -cf /tmp/s03-sudoers.$$ && install -m 0440 -o root -g root /tmp/s03-sudoers.$$ /etc/sudoers.d/s03-openclaw
  rm -f /tmp/s03-sudoers.$$
  systemctl daemon-reload
fi

W="$SRC/deploy/openclaw/workspaces"
H="$SRC/deploy/hermes"
cp -r "$W/s03-research/." "$R/srv/s03-research/"     # 研究副本的规则、技能、子 agent 任务模板（两种 agent 都用）
cp -r "$W/s03-review/." "$R/srv/s03-review/"
fake || chown -R "$OC_USER:$OC_USER" /srv/s03-research /srv/s03-review/AGENTS.md /srv/s03-review/skills
SD="$R/etc/systemd/system"
if [[ $AGENT == openclaw ]]; then
  say "6/8 OpenClaw 工作区与技能"
  for a in s03-ops s03-analyst; do
    install -d -m 0750 "$OC_HOME/.openclaw/workspace-$a"
    cp -r "$W/$a/." "$OC_HOME/.openclaw/workspace-$a/"
    fake || chown -R "$OC_USER:$OC_USER" "$OC_HOME/.openclaw/workspace-$a"
  done
  install -d -m 0750 "$R/etc/s03/openclaw-templates"
  install -m 0640 "$SRC/deploy/openclaw/openclaw.s03.json5" "$SRC/deploy/openclaw/exec-approvals.s03.json" "$R/etc/s03/openclaw-templates/"
  # 从 Hermes 版切回：移除 Hermes 的 drop-in 与告警队列单元
  fake || systemctl disable --now s03-hermes-alerts.path 2>/dev/null || true
  rm -rf "$SD/s03-hermes-alerts.path" "$SD/s03-hermes-alerts.service"
  for u in s03-wake-daily.service s03-wake-weekly.service s03-notify-ops@.service s03-ft-monitor.service; do rm -f "$SD/$u.d/hermes.conf"; done
else
  say "6/8 Hermes：一个 agent + 普通子 agent（v2.42）"
  # 规则与技能都由 root 拥有，agent 只读，不能改自己的规则
  install -d -m 0755 "$R/srv/s03-agent" "$R/usr/local/share/s03/hermes-skills"
  install -m 0644 "$H/AGENTS.md" "$R/srv/s03-agent/AGENTS.md"
  install -d -m 0755 "$R/srv/s03-agent/roles"
  install -m 0644 "$H"/roles/*.md "$R/srv/s03-agent/roles/"
  for a in s03-ops s03-analyst s03-research s03-review; do
    for sk in "$W/$a/skills"/*; do install -D -m 0644 "$sk/SKILL.md" "$R/usr/local/share/s03/hermes-skills/$(basename "$sk")/SKILL.md"; done
  done
  install -d -m 0750 "$R/etc/s03/hermes-templates"
  install -m 0640 "$H/config.s03.yaml" "$R/etc/s03/hermes-templates/"
  own "root:$OC_USER" "$R/etc/s03/hermes-templates" "$R/etc/s03/hermes-templates/config.s03.yaml"
  if newfile "$E/hermes.env"; then install -m 0644 "$H/hermes.env.example" "$E/hermes.env"; fi
  chmod 0644 "$E/hermes.env"                          # 不含密钥；唤醒单元以 agent 用户读入
  for b in s03-hermes-wake s03-hermes-alerts; do install -D -m 0755 "$SRC/deploy/bin/$b" "$R/usr/local/lib/s03/$b"; done
  # 告警队列：监控（s03trader）写，agent 只读
  install -d -m 2750 "$R/var/lib/s03-agent-alerts"; own "s03trader:$OC_USER" "$R/var/lib/s03-agent-alerts"
  OC_HOME_REAL="${OC_HOME#"$R"}"
  sub() { sed "s#@AGENT_USER@#$OC_USER#g; s#@AGENT_HOME@#$OC_HOME_REAL#g" "$1" > "$2"; chmod 0644 "$2"; }
  for u in s03-wake-daily.service s03-wake-weekly.service s03-notify-ops@.service s03-ft-monitor.service; do
    install -d "$SD/$u.d"; sub "$H/systemd/$u.d/hermes.conf" "$SD/$u.d/hermes.conf"
  done
  sub "$H/systemd/s03-hermes-alerts.path" "$SD/s03-hermes-alerts.path"
  sub "$H/systemd/s03-hermes-alerts.service" "$SD/s03-hermes-alerts.service"
  fake || systemctl daemon-reload
fi

say "7/8 启用服务与定时器（不启动 freqtrade）"
if ! fake; then
  systemctl enable s03-freqtrade.service s03-ft-monitor.service s03-ft-gate.service \
    s03-equity-events.timer s03-heartbeat.timer s03-wake-daily.timer s03-wake-weekly.timer
  [[ $AGENT == hermes ]] && systemctl enable s03-hermes-alerts.path
  systemctl start s03-equity-events.service || echo "（可选）美股财报日历首次生成失败：s03ft status 会显示；只影响美股合约的财报窗口"
  if [[ $WITH_NEWS == 1 ]]; then
    systemctl enable s03-news.timer
    echo "新闻守卫（Odaily，不需要密钥）：先自检 /opt/s03/venv/bin/python -m fwresearch news check，再 systemctl start s03-news.timer；s03ft status 的 news_guard 应为 ok"
    systemctl enable s03-news-eqn.service
    echo "EQN 事件触发扫描（不需要密钥）：先自检 /opt/s03/venv/bin/python -m fwresearch news eqn-check，再 systemctl start s03-news-eqn"
  fi
fi

say "8/8 自检"
if ! fake; then sudo -u "$OC_USER" /usr/local/bin/s03ft doctor || true; fi

cat <<EOF

部署文件已就位。还需要你本人完成（按顺序）：
  1. 编辑 /etc/s03/ft-trader.env 填入 Binance API Key；/etc/s03/heartbeat.env 填心跳地址。
  2. agent（$AGENT）：
     - openclaw：合并 /etc/s03/openclaw-templates/openclaw.s03.json5 到 OpenClaw 配置（hooks.token 用 /etc/s03/openclaw-hooks.env 里的值），
       导入 exec-approvals.s03.json，然后 openclaw doctor。
     - hermes：以 $OC_USER 用户 hermes profile create s03，把 /etc/s03/hermes-templates/config.s03.yaml 合并进这个 profile 的 config.yaml，
       设置模型后 hermes -p s03 doctor；在 /etc/s03/hermes.env 填 S03_HERMES_DELIVER（结果发到哪里）；
       monitor.toml 里关掉 [openclaw]、打开 [agent_spool]。说明见 deploy/hermes/README.md。
  3. 首次启动由你执行：systemctl start s03-ft-gate s03-ft-monitor s03-freqtrade，再以 $OC_USER 用户运行 s03ft doctor。
  4. dry_run 默认为 true；改为 false 属于 G9，只能由你在 /etc/s03/ft-config.json 中修改并重启。
  5. （可选）新闻事件守卫（Odaily，不需要密钥）：用 --with-news 重跑本脚本后自检：
     cd /opt/s03/ft-s03 && /opt/s03/venv/bin/python -m fwresearch news check
     ok: true 后 systemctl start s03-news.timer；s03ft status 的 news_guard 应为 ok。
     EQN 事件触发扫描（v2.22，不需要密钥）：cd /opt/s03/ft-s03 && /opt/s03/venv/bin/python -m fwresearch news eqn-check 通过后
     systemctl start s03-news-eqn；python -m fwresearch news events --events-out /var/lib/s03-news/news_events.json 查看事件。
EOF
