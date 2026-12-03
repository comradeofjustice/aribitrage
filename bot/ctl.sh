#!/usr/bin/env bash
# 两个常驻容器的启停脚本（不是 Docker，就是后台常驻进程）：
#   collector  监控采集器（容器1，7×24 收行情写数据库）
#   browser    常开浏览器（容器2，登录一次长期保持，bot 连它下单）
# bot 本身不在这里管——你自己在终端 `python bot.py` 启停，方便调试。
#
# 用法：
#   ./ctl.sh start            # 两个容器都起来（已在跑的跳过）
#   ./ctl.sh start collector  # 只起采集器
#   ./ctl.sh stop             # 两个都停
#   ./ctl.sh restart collector
#   ./ctl.sh status           # 看谁在跑 + 最近心跳
#   ./ctl.sh logs collector   # 跟踪日志（Ctrl+C 退出）
#
# 换 Python 环境：  HIBT_PY=/path/to/python ./ctl.sh start

set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"
PY="${HIBT_PY:-/Users/drchensiyuan/miniconda3/envs/eventcontract/bin/python}"
RUN="$DIR/run"; LOGS="$DIR/logs"
mkdir -p "$RUN" "$LOGS"

svc_script() { case "$1" in collector) echo "collector.py";; browser) echo "keepbrowser.py";; *) echo "";; esac; }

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

targets() { case "${1:-all}" in all|"") echo "collector browser";; *) echo "$1";; esac; }

cmd="${1:-status}"; shift || true
case "$cmd" in
  start)   for s in $(targets "${1:-all}"); do start_one "$s"; done;;
  stop)    for s in $(targets "${1:-all}"); do stop_one "$s"; done;;
  restart) for s in $(targets "${1:-all}"); do stop_one "$s"; start_one "$s"; done;;
  status)
    echo "容器状态（数据库是 MySQL 服务，由 brew services 管；bot 请自行在终端启动）："
    for s in $(targets "${1:-all}"); do status_one "$s"; done
    # MySQL 服务 + prices 行数
    info="$("$PY" -c "import db; d=db.get(); c=d._cursor(); c.execute('SELECT COUNT(*) FROM prices'); print('✓ MySQL 可连，prices', c.fetchone()[0], '行')" 2>/dev/null || echo '✗ MySQL 连不上（brew services start mysql 起服务？）')"
    echo "  $info";;
  logs)    name="${1:-collector}"; echo "跟踪 logs/$name.log（Ctrl+C 退出）"; tail -n 30 -f "$LOGS/$name.log";;
  *) echo "用法: ./ctl.sh {start|stop|restart|status|logs} [collector|browser|all]"; exit 1;;
esac
