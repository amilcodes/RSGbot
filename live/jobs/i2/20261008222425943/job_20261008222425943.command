#!/bin/zsh
export RSG_LIVE_IN_TERMINAL=1
export PYTHONUNBUFFERED=1
export RSG__CLIENT__RENDER_DISTANCE=8
export RSG__CLIENT__MAX_FPS=30
export RSG__CLIENT__ENTITY_DISTANCE_SCALING=1.0
export RSG__CLIENT__PARTICLES=minimal
export RSG__CLIENT__GUI_SCALE=3
export RSG__CLIENT__WINDOW_WIDTH=2992
export RSG__CLIENT__WINDOW_HEIGHT=1800
export RSG__CLIENT__GAMMA=5.0
export RSG__CLIENT__FOV_NORMAL=110
export RSG__CLIENT__MOUSE_SENSITIVITY=0.5
export RSG__CLIENT__PAUSE_ON_LOST_FOCUS=false
export RSG__RUN__PREFERRED_PAUSE_VARIANT=f3_esc
export RSG__PATHS__CLIENT_JAR_PATH='/Users/AmilAgrawal/Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar'
export RSG_PRACTICE_GAME_DIR='/Users/AmilAgrawal/Library/Application Support/minecraft-rsg-practice-2'
cd '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent'
echo $$ > '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/i2/20261008222425943/pid'
'/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/.venv/bin/python' -m rsg.live run S1_wood_to_stone --arbiter commander --mode training --background --instance 2 --knowledge none --commander-config '{"provider":"claude_code","commander":{"model":"claude-sonnet-5-5","effort":"medium","timeout_s":60.0},"budget":{"usd_per_hour":60.0,"calls_per_hour":{"commander":150,"escalation":120,"glance":400,"critic":80},"min_calls":12},"escalation":{"model":"claude-opus-5-5","effort":"medium","timeout_s":120.0},"checkin":{"authority":"advisory","cadence_s":null},"critic_cfg":{"enabled":true},"pause_health":{"enabled":true,"max_leaks":2},"progress_stop":true,"collect_loop":true,"pending_drops":true,"layered_stuck":true,"incident_capture":true}' --variant 0 --operator-log '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/operator_log.md' --results '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/attempts/results.json' --fix-note 'ab 20261008-222420-S1_wood_to_stone-direct2@early-vs-commander@early round 0' > '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/i2/20261008222425943/stdout' 2> '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/i2/20261008222425943/stderr'
rc=$?
echo $rc > '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/i2/20261008222425943/rc.tmp' && mv '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/i2/20261008222425943/rc.tmp' '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/i2/20261008222425943/rc'
(sleep 0.3; osascript -e 'tell application "Terminal" to close (every window whose name contains "job_20261008222425943")') >/dev/null 2>&1 &!
exit 0
