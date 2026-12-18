#!/bin/bash
# 重启调试中心：结束正在监听 7461 端口的进程，再在后台启动（日志 data/app.log）
cd "$(dirname "$0")/.." || exit 1
PORT="${PORT:-7461}"
pid=$(ss -ltnp 2>/dev/null | grep ":$PORT " | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)
if [ -n "$pid" ]; then
    echo "结束旧进程 $pid"
    kill -TERM "$pid"      # 软件收到后会先释放仪器（示波器退出远程）再退出
    for _ in $(seq 1 40); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
    if kill -0 "$pid" 2>/dev/null; then echo "旧进程 10 秒未退出，强制结束"; kill -9 "$pid"; sleep 0.5; fi
fi
setsid nohup .venv/bin/python app.py > data/app.log 2>&1 < /dev/null &
for _ in $(seq 1 40); do
    sleep 0.25
    new=$(ss -ltnp 2>/dev/null | grep ":$PORT " | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)
    [ -n "$new" ] && { echo "已启动，新进程 $new，网址 http://127.0.0.1:$PORT"; exit 0; }
done
echo "启动失败，见 data/app.log："; tail -5 data/app.log; exit 1
