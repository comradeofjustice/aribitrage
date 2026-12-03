#!/usr/bin/env bash
# 常开浏览器的启停脚本（原生后台常驻进程，非 Docker）。
#   browser    常开浏览器（登录一次长期保持，bot 连它下单）
# MySQL 和采集器已改到 Docker（docker compose up -d），不在这里管。
# bot 也不在这里管——你自己在终端 `python bot.py` 启停，方便调试。
#
# 用法：
#   ./ctl.sh start            # 起浏览器
#   ./ctl.sh stop             # 停浏览器
#   ./ctl.sh restart
#   ./ctl.sh status           # 看浏览器 + Docker 的 mysql/采集器 + prices 行数
#   ./ctl.sh logs browser     # 跟踪浏览器日志（Ctrl+C 退出）
#
# 换 Python 环境：  HIBT_PY=/path/to/python ./ctl.sh start

set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
PY="${HIBT_PY:-/Users/drchensiyuan/miniconda3/envs/eventcontract/bin/python}"
DOCKER="${HIBT_DOCKER:-$HOME/.docker/bin/docker}"; [ -x "$DOCKER" ] || DOCKER="docker"
RUN="$DIR/run"; LOGS="$DIR/logs"
mkdir -p "$RUN" "$LOGS"

svc_script() { case "$1" in browser) echo "keepbrowser.py";; *) echo "";; esac; }

is_running() {  # $1=name -> 0 if running
  local pf="$RUN/$1.pid"
  [ -f "$pf" ] || return 1
  local pid; pid="$(cat "$pf")"
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

start_one() {
  local name="$1"; local script; script="$(svc_script "$name")"
  [ -n "$script" ] || { echo "未知容器：$name"; return 1; }
  if is_running "$name"; then echo "✓ $name 已在运行（PID $(cat "$RUN/$name.pid")）"; return 0; fi
  nohup "$PY" -u "$script" >>"$LOGS/$name.log" 2>&1 &
  echo $! > "$RUN/$name.pid"
  sleep 1
  if is_running "$name"; then
    echo "▶ 启动 $name（PID $(cat "$RUN/$name.pid")）｜日志 logs/$name.log"
    [ "$name" = browser ] && echo "   → 浏览器窗口已弹出，请在其中登录 HiBT 一次（登录态存入 .hibt_profile，长期保留）。"
  else
    echo "✗ $name 启动失败，看 logs/$name.log"; tail -n 5 "$LOGS/$name.log" || true
  fi
}

stop_one() {
  local name="$1"
  if ! is_running "$name"; then echo "· $name 未在运行"; rm -f "$RUN/$name.pid"; return 0; fi
  local pid; pid="$(cat "$RUN/$name.pid")"
  kill "$pid" 2>/dev/null || true
  for _ in 1 2 3 4 5; do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  kill -9 "$pid" 2>/dev/null || true
  rm -f "$RUN/$name.pid"
  echo "■ 已停止 $name（原 PID $pid）"
}

status_one() {
  local name="$1"
  if is_running "$name"; then
    local pid; pid="$(cat "$RUN/$name.pid")"
    echo "✓ $name  运行中  PID $pid"
    [ -f "$LOGS/$name.log" ] && echo "    最近：$(tail -n 1 "$LOGS/$name.log")"
  else
    echo "✗ $name  未运行"
  fi
}

targets() { case "${1:-all}" in all|"") echo "browser";; *) echo "$1";; esac; }

cmd="${1:-status}"; shift || true
case "$cmd" in
  start)   for s in $(targets "${1:-all}"); do start_one "$s"; done;;
  stop)    for s in $(targets "${1:-all}"); do stop_one "$s"; done;;
  restart) for s in $(targets "${1:-all}"); do stop_one "$s"; start_one "$s"; done;;
  status)
    echo "浏览器（原生常驻）："
    for s in $(targets "${1:-all}"); do status_one "$s"; done
    echo "Docker（MySQL + 采集器）："
    "$DOCKER" compose ps 2>/dev/null | sed 's/^/  /' || echo "  ✗ docker compose 读不到（Docker Desktop 没开？）"
    # MySQL + prices 行数（连 127.0.0.1:3306 映射端口）
    info="$("$PY" -c "import db; d=db.get(); c=d._cursor(); c.execute('SELECT COUNT(*) FROM prices'); print('✓ MySQL 可连，prices', c.fetchone()[0], '行')" 2>/dev/null || echo '✗ MySQL 连不上（docker compose up -d 起容器？）')"
    echo "  $info";;
  logs)    name="${1:-browser}"; echo "跟踪 logs/$name.log（Ctrl+C 退出）"; tail -n 30 -f "$LOGS/$name.log";;
  *) echo "用法: ./ctl.sh {start|stop|restart|status|logs} [browser]（MySQL/采集器用 docker compose）"; exit 1;;
esac
