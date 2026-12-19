#!/bin/bash
#$ -N feedcase_mon
#$ -P NVE-Flom
#$ -l h_rss=5G,mem_free=5G,h_data=5G
#$ -l h_rt=1:00:00
#$ -q operational-r8.q
#$ -j y
#$ -o /lustre/storeB/project/metkl/senorge2/case/case_real_v3/log/sge/
#$ -S /bin/bash

set -euo pipefail
REPO=${FEEDCASE_REPO:-/home/klimatop/projects/r8/feedcase}
CONFIG=${1:-$REPO/config/case_v3_storeB.toml}
ROOT=$(sed -n 's/^root *= *"\(.*\)"/\1/p' "$CONFIG" | head -1)
export TMPDIR=${ROOT:?no root in $CONFIG}/run/tmp
mkdir -p "$TMPDIR" "$ROOT/log/sge"
export PATH=$HOME/.local/bin:$PATH
export UV_LINK_MODE=copy
[ -f "$HOME/etc/uv_env.sh" ] && source "$HOME/etc/uv_env.sh" && export TMPDIR="$ROOT/run/tmp"

echo "$(date -u +%Y-%m-%dT%H:%M:%S) start: feedcase monitor"
cd "$REPO"
uv run --frozen --with matplotlib python -m feedcase.monitor.run "$CONFIG"
rc=$?
echo "$(date -u +%Y-%m-%dT%H:%M:%S) end: exit $rc"
exit $rc
