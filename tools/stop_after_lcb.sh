#!/bin/bash
# Stop the minimax resume run right after LCB writes its sidecar, so the recon
# pack does not spend ~55 minutes hitting the 300s turn clock for nothing.
cd "$(dirname "$0")/.." || exit 1
side="records/2026-12-08T05:33:55-minimax-m3.1-flash-4x3090-pack7-lcb-v6-30-bench.json"
for _ in $(seq 1 240); do
  [ -f "$side" ] && break
  sleep 5
done
if [ ! -f "$side" ]; then
  echo "[watcher] lcb sidecar never appeared"
  exit 1
fi
sleep 2
pid=$(python3 -c "import json;print(json.load(open('state.json'))['pid'])")
kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null
sleep 4
python3 -c "import json;json.dump({'pid': 0}, open('state.json','w'))"
echo "[watcher] stopped the run after lcb; recon skipped"
