#!/bin/bash
# Double-click on the Mac: starts The Line if it is not running, then opens the page.
cd "$(dirname "$0")" || exit 1
mkdir -p local
PORT=$(python3 -c "import json;print(json.load(open('config.json')).get('port',5120))" 2>/dev/null || echo 5120)
if ! lsof -nP -tiTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  nohup python3 -u server.py > local/server.log 2>&1 &
  sleep 1.5
fi
open "http://127.0.0.1:$PORT/"
