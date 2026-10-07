#!/bin/zsh
export RSG_LIVE_IN_TERMINAL=1
export PYTHONUNBUFFERED=1
export RSG__PATHS__CLIENT_JAR_PATH='/Users/AmilAgrawal/Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar'
export RSG_SENTINEL=1
export RSG__CLIENT__GUI_SCALE=3
export RSG__CLIENT__WINDOW_WIDTH=2992
export RSG__CLIENT__WINDOW_HEIGHT=1800
export RSG__CLIENT__GAMMA=5.0
export RSG__CLIENT__FOV_NORMAL=110
export RSG__CLIENT__RENDER_DISTANCE=12
export RSG__CLIENT__MOUSE_SENSITIVITY=0.5
export RSG__CLIENT__PAUSE_ON_LOST_FOCUS=false
export RSG__RUN__PREFERRED_PAUSE_VARIANT=f3_esc
cd '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent'
echo $$ > '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007162021433/pid'
'/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/.venv/bin/python' -m rsg.live run S1_wood_to_stone --arbiter commander --commander-config '{"budget": {"usd_per_hour": 360.0, "calls_per_hour": {"commander": 4800, "escalation": 720, "glance": 720, "critic": 120}}}' --mode training --background --variant 1 --igt-budget 600 --operator-log ../live/operator_log.md > '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007162021433/stdout' 2> '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007162021433/stderr'
rc=$?
echo $rc > '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007162021433/rc.tmp' && mv '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007162021433/rc.tmp' '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007162021433/rc'
(sleep 0.3; osascript -e 'tell application "Terminal" to close (every window whose name contains "job_20261007162021433")') >/dev/null 2>&1 &!
exit 0
