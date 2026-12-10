#!/usr/bin/env bash
# #24 QC flow (DECISIONS T49, T50): bring one finished batch (after the batch driver's 05b / 05c / 17_roads / 06_tile) into
# the city: 05a deslate -> 05c / 17_roads again with the deslated photo colours (skipped when up to date) -> 05f clean
# -> 05g repair -> 23_qc report -> 20_city (refuses while spots are open).
# New batches: run 05a_deslate BEFORE 05b, so the AI never sees the flat dark slate photo (round 4 root fix).
# Open spots: look at out/qa/qc/<d>/report.html, fix (05b --redraw <ids> --late --attempts 0, then rerun this)
# or accept them in config/qc_accept.yaml with a reason (only if invisible at normal zoom), then rerun. Sunset
# (20_sunset / 20_city --look) is NOT made here: owner 2026-11-21, sunset once at the very end.
#   pipeline/city_add.sh stadtwald     (env TF_DATA_ROOT as for the other steps)
set -u
D=${1:?district}
cd "$(dirname "$0")/.." || exit 1
P=${P:-.venv/Scripts/python}
export PYTHONIOENCODING=utf-8 PYTHONUNBUFFERED=1
step() { echo "== $(date +%F_%T) $*"; "$@" || { echo "FAILED: $*"; exit 1; }; }
step $P pipeline/05a_deslate.py --district "$D"
step $P pipeline/05c_ai_recolour.py --district "$D"
step $P pipeline/17_roads.py --district "$D" --v2
step $P pipeline/17_roads.py --district "$D" --v5
$P pipeline/05e_recut.py --district "$D" --force || echo "05e: not a union_crop district (ok)"
step $P pipeline/05f_clean.py --district "$D"
step $P pipeline/05g_repair.py --district "$D"
step $P pipeline/23_qc.py --district "$D"
$P pipeline/23_qc.py --district "$D" --gate --no-crops || { echo "QC: open spots in out/qa/qc/$D/report.html (fix or accept, then rerun)"; exit 2; }
step $P pipeline/20_city.py --district "$D"
step $P pipeline/24_edge.py --district city   # island map edge outline (web/edge.js) follows the new city outline
echo "== $D in the city (sunset later, once)"
