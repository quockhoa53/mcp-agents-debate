#!/bin/bash
# Mở đấu trường agents-debate trên macOS như một app: nhấp đúp file này trong Finder.
# - Nếu đấu trường đang chạy: chỉ mở trình duyệt.
# - Nếu chưa: chạy ngầm (vẫn sống sau khi đóng cửa sổ Terminal) rồi mở trình duyệt.
# Tắt đấu trường: chạy `./arena.command stop`.
# Lần đầu: `chmod +x arena.command` nếu Finder báo không có quyền chạy.

ROOT="$(cd "$(dirname "$0")" && pwd)"
PORT=8765
URL="http://127.0.0.1:${PORT}/"
PY="$ROOT/.venv/bin/python"
LOG="$HOME/.review-room/arena-ui.log"

alive() { curl -s -o /dev/null -m 1 "$URL"; }

if [ "$1" = "stop" ]; then
  pids="$(lsof -ti "tcp:${PORT}" -sTCP:LISTEN 2>/dev/null)"
  if [ -n "$pids" ]; then
    kill $pids && echo "Đã tắt đấu trường (PID $pids)."
  else
    echo "Đấu trường không chạy."
  fi
  exit 0
fi

if [ ! -x "$PY" ]; then
  echo "Không tìm thấy $PY"
  echo "Hãy cài môi trường ảo theo README (mục 4) trước."
  read -r -p "Nhấn Enter để đóng..." _
  exit 1
fi

if alive; then
  open "$URL"
  exit 0
fi

mkdir -p "$(dirname "$LOG")"
nohup "$PY" -m review_room.ui --port "$PORT" >"$LOG" 2>&1 &
disown

# Chờ server lên (tối đa ~10 giây) rồi mở trình duyệt.
for _ in $(seq 1 20); do
  if alive; then
    open "$URL"
    echo "Đấu trường đang chạy ngầm ở $URL — có thể đóng cửa sổ Terminal này."
    exit 0
  fi
  sleep 0.5
done

echo "Đấu trường chưa khởi động được sau 10 giây. Log: $LOG"
tail -n 20 "$LOG"
read -r -p "Nhấn Enter để đóng..." _
exit 1
