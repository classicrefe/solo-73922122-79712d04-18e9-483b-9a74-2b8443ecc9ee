#!/usr/bin/env bash
# 演示脚本：覆录后的找回 + 一次被退回的更正。
# 用法：先启动服务（docker compose up --build 或 uvicorn app.main:app），
#       再执行 scripts/demo.sh [BASE_URL]（默认 http://127.0.0.1:8000）。
set -euo pipefail

BASE="${1:-http://127.0.0.1:8000}"

pp() { python3 -m json.tool; }
say() { printf '\n\033[1m== %s ==\033[0m\n' "$*"; }

say "1. 建一盘四轨磁带"
TAPE_ID=$(curl -s -X POST "$BASE/tapes" -H 'Content-Type: application/json' \
    -d '{"name":"四轨母带 A"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["tape_id"])')
echo "tape_id = $TAPE_ID"

say "2. 录入原声 R-ORIG：轨1 [0,1000)"
curl -s -X POST "$BASE/tapes/$TAPE_ID/operations" -H 'Content-Type: application/json' \
    -d '{"type":"record","recording_id":"R-ORIG","track":1,"start":0,"end":1000}' | pp

say "3. 等长转录备份：轨1 [0,1000) -> 轨2 [2000,3000)"
curl -s -X POST "$BASE/tapes/$TAPE_ID/operations" -H 'Content-Type: application/json' \
    -d '{"type":"transcribe","source_track":1,"target_track":2,"source_start":0,"source_end":1000,"target_start":2000}' | pp

say "4. 擦除轨2 [2200,2300)（备份缺一段，对应原声 200-300，轨1 还在）"
curl -s -X POST "$BASE/tapes/$TAPE_ID/operations" -H 'Content-Type: application/json' \
    -d '{"type":"erase","track":2,"start":2200,"end":2300}' | pp

say "5. 新录音 R-OVER 覆录轨1 [300,600)（原声 300-600 在轨1 被盖掉）"
curl -s -X POST "$BASE/tapes/$TAPE_ID/operations" -H 'Content-Type: application/json' \
    -d '{"type":"record","recording_id":"R-OVER","track":1,"start":300,"end":600}' | pp

say "6. 擦除轨2 [2500,2600)（原声 500-600 两处都没了）"
curl -s -X POST "$BASE/tapes/$TAPE_ID/operations" -H 'Content-Type: application/json' \
    -d '{"type":"erase","track":2,"start":2500,"end":2600}' | pp

say "7. 找回 R-ORIG [0,1000)：覆录段去轨2 找，[500,600) 标缺口"
curl -s "$BASE/tapes/$TAPE_ID/recordings/R-ORIG/recovery?start=0&end=1000" | pp

say "8. 更正第1条：原声改为 [0,500) —— 第2条转录会读到空段，更正被退回"
curl -s -w '\nHTTP %{http_code}\n' -X PUT "$BASE/tapes/$TAPE_ID/operations/1" \
    -H 'Content-Type: application/json' \
    -d '{"type":"record","recording_id":"R-ORIG","track":1,"start":0,"end":500}'

say "9. 退回后再查：操作单未变，找回结果与第7步一致"
curl -s "$BASE/tapes/$TAPE_ID/recordings/R-ORIG/recovery?start=0&end=1000" | pp
