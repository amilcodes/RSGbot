#!/bin/zsh
export RSG_LIVE_IN_TERMINAL=1
export PYTHONUNBUFFERED=1
export RSG__PATHS__CLIENT_JAR_PATH='/Users/AmilAgrawal/Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar'
export RSG__CLIENT__WINDOW_WIDTH=1708
export RSG__CLIENT__WINDOW_HEIGHT=960
export RSG__CLIENT__GUI_SCALE=3
export RSG__CLIENT__GAMMA=5.0
export RSG__CLIENT__FOV_NORMAL=110
export RSG__CLIENT__RENDER_DISTANCE=12
export RSG__CLIENT__MOUSE_SENSITIVITY=0.5
export RSG__CLIENT__PAUSE_ON_LOST_FOCUS=false
export RSG__RUN__PREFERRED_PAUSE_VARIANT=f3_esc
cd '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent'
echo $$ > '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007154200545/pid'
'/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/.venv/bin/python' '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/scripts/diag_aim_calibration.py' --settle 0.08 0.5 > '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007154200545/stdout' 2> '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007154200545/stderr'
rc=$?
echo $rc > '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007154200545/rc.tmp' && mv '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007154200545/rc.tmp' '/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/live/jobs/20261007154200545/rc'
(sleep 0.3; osascript -e 'tell application "Terminal" to close (every window whose name contains "job_20261007154200545")') >/dev/null 2>&1 &!
exit 0
