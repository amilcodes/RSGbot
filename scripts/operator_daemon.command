#!/bin/zsh
# rsg operator pause daemon (Ctrl+Alt+Shift+P = pause/resume; Ctrl+Alt+Shift+K = kill switch).
# Launch with: open -g -a Terminal scripts/operator_daemon.command  (Terminal holds Input Monitoring).
# Single instance: the daemon locks ~/.rsg/operator_daemon.pid and exits 2 if another copy holds it.
# A crash restarts it (up to 20 times); a clean stop (0), "already running" (2) or missing
# permissions (3) end the loop. It never types or clicks anything.
REPO="${0:A:h:h}"
PY="$REPO/.venv/bin/python"
LOG="$HOME/.rsg/operator_daemon.log"
mkdir -p -m 700 "$HOME/.rsg"
cd "$REPO" || exit 1
printf '\033]0;rsg operator pause daemon\007'
echo "rsg operator pause daemon  (Ctrl+Alt+Shift+P = pause/resume, Ctrl+Alt+Shift+K = kill switch)"
echo "Leave this window open. Close it or run 'python -m rsg operator stop' to end the daemon."
tries=0
while true; do
  "$PY" -m rsg.shell.operator_daemon "$@" 2>&1 | tee -a "$LOG"
  rc=${pipestatus[1]}
  case $rc in
    0) echo "daemon stopped"; break ;;
    2) echo "daemon already running; this window can be closed"; break ;;
    3) echo "daemon could not start (Input Monitoring / Accessibility for Terminal?)"; break ;;
  esac
  tries=$((tries + 1))
  if [ $tries -ge 20 ]; then echo "daemon crashed $tries times; giving up"; break; fi
  echo "daemon exited rc=$rc; restarting in 3 s ($tries)"
  sleep 3
done
