#!/bin/zsh
# Sequential fight benches (lockstep, scripted pilot); one result line per trial in live/bench/fight_series.jsonl
cd "$(dirname "$0")/../../rsg-agent"
export RSG__PATHS__CLIENT_JAR_PATH="$HOME/Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar" RSG_GUARD_SWAP_GROWTH_DISK_GB=3 RSG_LIVE_FRAME_PERIOD_S=30
OUT=../live/bench/fight_series.jsonl
for seg in "$@"; do
  .venv/bin/python -m rsg.practice.oracle_cli call tick.unfreeze '{}' --instance 1 --mutate >/dev/null 2>&1
  PYTHONPATH=. .venv/bin/python scripts/bench_respawn.py 1 >/dev/null 2>&1
  PYTHONPATH=. .venv/bin/python scripts/bench_action_mix.py --instance 1 --lockstep on --igt-budget 25 --mix fight --segment $seg > ../live/logs/bench-series-last.log 2>&1
  D=$(ls -td ../live/attempts/i1/$seg/*/ | head -1)
  tail -1 ../live/logs/bench-series-last.log | python3 -c "
import json,sys,re
d=json.loads(sys.stdin.read()); m=re.search(r'\[\"(fight: [^\"]*)', open('$D/decisions.md').read())
print(json.dumps({'segment':'$seg','attempt':'$D'.rstrip('/').split('/')[-1],'outcome':d.get('outcome'),'score':d.get('fight_score'),'fight':m.group(1)[:300] if m else None}))" >> $OUT
done
