#!/usr/bin/env bash
# #24 shared helpers for detached batch drivers (bash, Git Bash on Windows). Source it:
#   . pipeline/driver_lib.sh; L=/e/tiny-frankfurt-work/render_<batch>; P=.venv/Scripts/python
#   comfy_lock_take <name>      # wait while another run holds the local ComfyUI, then hold it (released on exit)
#   NEED=45 run $P pipeline/...  # RAM / C: guard, log, append output to $L/steps.log
#   comfy_lock_release          # only removes the lock if this run owns it
# One local ComfyUI at a time: the lock file names its owner ("<name> <pid>"); only the owner removes it, so a driver
# that exits never deletes another driver's lock.
COMFY_LOCK=${COMFY_LOCK:-/e/tiny-frankfurt-work/comfy.lock}
GUARD_C_GB=${GUARD_C_GB:-5}       # free C: (GB) before each heavy step
GUARD_WAIT_S=${GUARD_WAIT_S:-300}

log() { echo "== $(date +%F_%T) $*" | tee -a "$L/driver.log"; }

free_ram_10() {  # free RAM in 0.1 GB
  $P -c "import ctypes as c
class M(c.Structure):_fields_=[('l',c.c_ulong),('d',c.c_ulong)]+[(k,c.c_ulonglong) for k in 'tapqvwx']
m=M();m.l=c.sizeof(M);c.windll.kernel32.GlobalMemoryStatusEx(c.byref(m));print(int(m.a/1e9*10))" 2>/dev/null
}

guard() {  # C: >= GUARD_C_GB and RAM >= NEED/10 GB (default 3 GB) free, else wait
  while :; do
    local c r
    c=$(df -BG --output=avail /c | tail -1 | tr -dc 0-9)
    r=$(free_ram_10)
    [ "$c" -ge "$GUARD_C_GB" ] && [ "${r:-0}" -ge "${NEED:-30}" ] && return
    log "guard: C: ${c} GB, RAM ${r}/10 GB free -> wait $GUARD_WAIT_S s"; sleep "$GUARD_WAIT_S"
  done
}

run() { guard; log "$*"; "$@" >> "$L/steps.log" 2>&1 || { log "FAILED: $*"; return 1; }; }

COMFY_LOCK_OWNER=""
comfy_lock_take() {  # $1 = name; waits for a free lock (and no ComfyUI answering on :8188)
  local me="$1 $$"
  while :; do
    if [ ! -f "$COMFY_LOCK" ] && ! curl -s -m 3 http://127.0.0.1:8188/system_stats >/dev/null; then
      echo "$me" > "$COMFY_LOCK"
      sleep 2
      [ "$(cat "$COMFY_LOCK" 2>/dev/null)" = "$me" ] && break   # lost a race: wait again
    fi
    log "comfy.lock held ($(cat "$COMFY_LOCK" 2>/dev/null || echo 'ComfyUI on :8188')) -> wait 5 min"; sleep 300
  done
  COMFY_LOCK_OWNER="$me"
  trap comfy_lock_release EXIT
  log "comfy.lock taken ($me)"
}

comfy_lock_release() {
  if [ -n "$COMFY_LOCK_OWNER" ] && [ "$(cat "$COMFY_LOCK" 2>/dev/null)" = "$COMFY_LOCK_OWNER" ]; then
    rm -f "$COMFY_LOCK"; log "comfy.lock released"
  fi
  COMFY_LOCK_OWNER=""
}
