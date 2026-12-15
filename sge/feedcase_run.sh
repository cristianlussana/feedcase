#!/bin/bash
#$ -N feedcase_run
#$ -P NVE-Flom
#$ -l h_rss=8G,mem_free=8G,h_data=8G
#$ -l h_rt=72:00:00
#$ -q research-r8.q
#$ -j y
#$ -b n
#$ -S /bin/bash
#-----------------------------------------------------------------
# Any long feedcase run (copyv2, download of long periods, aggregate, monthly, ...) as an
# SGE job, by hand. ECA&D: sge/feedcase_ecad.sh.
# usage: qsub -o <LOG> sge/feedcase_run.sh <command> [options without --config]
#   e.g. qsub -o $L/copyv2.log sge/feedcase_run.sh copyv2 --from 1957-01-01 --to 2026-12-14
# Config: config/case_v3_storeB.toml unless FEEDCASE_CONFIG is set (qsub -v FEEDCASE_CONFIG=...).
# The log ends with "exit <code>". Temporary files on Lustre.
set -u
CMD=${1:?feedcase command, e.g. copyv2}
shift
REPO=${FEEDCASE_REPO:-/home/klimatop/projects/r8/feedcase}
CONFIG=${FEEDCASE_CONFIG:-$REPO/config/case_v3_storeB.toml}
ROOT=$(sed -n 's/^root *= *"\(.*\)"/\1/p' "$CONFIG" | head -1)
export TMPDIR=${ROOT:?no root in $CONFIG}/run/tmp
mkdir -p "$TMPDIR"
export PATH=$HOME/.local/bin:$PATH
export UV_LINK_MODE=copy
[ -f "$HOME/etc/uv_env.sh" ] && source "$HOME/etc/uv_env.sh" && export TMPDIR=$ROOT/run/tmp
echo "job_name job_id hostname ${JOB_NAME:-} ${JOB_ID:-} $HOSTNAME"
echo "$(date -u +%FT%T) start: feedcase $CMD --config $CONFIG $*"
cd "$REPO" || exit 2
uv run --frozen feedcase "$CMD" --config "$CONFIG" "$@"
rc=$?
echo "$(date -u +%FT%T) end: exit $rc"
exit $rc
