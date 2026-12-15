#!/bin/bash
#$ -N feedcase_ecad
#$ -P NVE-Flom
#$ -l h_rss=8G,mem_free=8G,h_data=8G
#$ -l h_rt=72:00:00
#$ -q research-r8.q
#$ -j y
#$ -b n
#$ -S /bin/bash
#-----------------------------------------------------------------
# feedcase ECA&D runs (build, compare, install) as an SGE job: they take hours for long
# periods (1957-2026: build ~2 h, compare ~11 h). By hand, never from cron.
# usage:
#   qsub -o <LOG> sge/feedcase_ecad.sh <build|compare|install> [feedcase ecad options]
# e.g.
#   L=/lustre/storeB/project/metkl/senorge2/case/case_real_v3/log/sge
#   qsub -o $L/ecad_build.log sge/feedcase_ecad.sh build --from 1957-01-01 --to 2026-07-31
#   qsub -o $L/ecad_install.log sge/feedcase_ecad.sh install --release 20260812
# The config is config/case_v3_storeB.toml unless FEEDCASE_CONFIG is set (qsub -v
# FEEDCASE_CONFIG=...). Queue and limits as CASE v2's ECA&D job (research-r8.q, 72 h);
# memory: a 1957-2026 RR build holds ~0.5 GB of values. Temporary files on Lustre.
set -u
ACTION=${1:?action: build, compare or install}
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
echo "$(date -u +%FT%T) start: feedcase ecad $ACTION --config $CONFIG $*"
cd "$REPO" || exit 2
uv run --frozen feedcase ecad "$ACTION" --config "$CONFIG" "$@"
rc=$?
echo "$(date -u +%FT%T) end: exit $rc"
exit $rc
