#!/bin/bash
#$ -N feedcase
#$ -P NVE-Flom
#$ -l h_rss=5G,mem_free=5G,h_data=5G
#$ -l h_rt=1:00:00
#$ -q operational-r8.q
#$ -j y
#$ -b n
#$ -S /bin/bash
#-----------------------------------------------------------------
# feedcase (CASE v3) operational cycle, submitted by cron (see sge/crontab_case_v3.txt).
# usage: qsub [-o LOG] feedcase_cycle.sh <hourly|catchup|daily|dailylate|monthly|eu_hourly|eu_catchup|it_hourly|it_catchup> [CONFIG]
# CONFIG defaults to config/case_v3_storeB.toml in the repo. Same SGE options as
# CASE v2's case2.sh. Temporary files on Lustre (never /tmp).
set -u
CYCLE=${1:?cycle name: hourly, catchup, daily, dailylate, monthly, or eu_<stream> (one European country, e.g. eu_dwd)}
REPO=${FEEDCASE_REPO:-/home/klimatop/projects/r8/feedcase}
CONFIG=${2:-$REPO/config/case_v3_storeB.toml}
# TMPDIR on Lustre, next to the store of this config (case_real_v3/run/tmp)
ROOT=$(sed -n 's/^root *= *"\(.*\)"/\1/p' "$CONFIG" | head -1)
export TMPDIR=${ROOT:?no root in $CONFIG}/run/tmp
mkdir -p "$TMPDIR"
export PATH=$HOME/.local/bin:$PATH
export UV_LINK_MODE=copy
[ -f "$HOME/etc/uv_env.sh" ] && source "$HOME/etc/uv_env.sh" && export TMPDIR=$ROOT/run/tmp
echo "job_name job_id hostname ${JOB_NAME:-} ${JOB_ID:-} $HOSTNAME"
echo "feedcase cycle $CYCLE --config $CONFIG (TMPDIR=$TMPDIR)"
cd "$REPO" || exit 2
exec uv run --frozen feedcase cycle "$CYCLE" --config "$CONFIG"
