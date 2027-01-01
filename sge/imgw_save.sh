#!/bin/bash
#$ -N imgw_save
#$ -P NVE-Flom
#$ -l h_rss=2G,mem_free=2G,h_data=2G
#$ -l h_rt=1:20:00
#$ -q operational-r8.q
#$ -j y
#$ -b n
#$ -S /bin/bash
#-----------------------------------------------------------------
# Poland (IMGW-PIB): save the newest values of the live services, every 5 minutes for 65 minutes; submitted every
# hour by cron (sge/crontab_case_v3.txt). The job mostly sleeps. Each poll writes its own small file, so an
# interruption loses only the time it lasts; runs overlap a little, which is harmless. docs/providers.md, Poland.
# usage: qsub [-o LOG] imgw_save.sh [CONFIG]
set -u
REPO=${FEEDCASE_REPO:-/home/klimatop/projects/r8/feedcase}
CONFIG=${1:-$REPO/config/case_v3_storeB.toml}
# TMPDIR on Lustre, next to the store of this config (case_real_v3/run/tmp)
ROOT=$(sed -n 's/^root *= *"\(.*\)"/\1/p' "$CONFIG" | head -1)
export TMPDIR=${ROOT:?no root in $CONFIG}/run/tmp
mkdir -p "$TMPDIR"
export PATH=$HOME/.local/bin:$PATH
export UV_LINK_MODE=copy
[ -f "$HOME/etc/uv_env.sh" ] && source "$HOME/etc/uv_env.sh" && export TMPDIR=$ROOT/run/tmp
echo "job_name job_id hostname ${JOB_NAME:-} ${JOB_ID:-} $HOSTNAME"
cd "$REPO" || exit 2
exec uv run --frozen feedcase imgw-save --config "$CONFIG"
