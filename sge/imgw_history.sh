#!/bin/bash
# Poland (IMGW-PIB) history: SGE jobs per year, newest year first, one at a time. Run on the login node, by hand:
#   sge/imgw_history.sh daily 1951 2026          official daily values, then the monthly files of the year
#   sge/imgw_history.sh hourly 1951 2026         hourly files, then the window files and the monthly files of the year
# The end of a year belongs to 1 January of the next one (rain 06->06, windows): that day and month are made again.
#   sge/imgw_history.sh -n daily 1951 2026       only show what would be submitted
# Jobs whose log ends with "end: exit 0" are skipped, but the later steps of a year are repeated with its first one. So
# after an interruption (maintenance empties the queue) or a failed year run the same command again: only what is
# missing is submitted. A repeated job adds to its log; nothing is deleted.
# Logs: case_real_v3/log/sge/imgw_*.log
set -eu
DRY=
if [ "${1:-}" = "-n" ]; then DRY=1; shift; fi
WHAT=${1:?daily or hourly}
Y0=${2:?first year}
Y1=${3:?last year}
case $WHAT in
  daily|hourly) ;;
  *) echo "daily or hourly, not $WHAT" >&2; exit 2 ;;
esac
REPO=${FEEDCASE_REPO:-/home/klimatop/projects/r8/feedcase}
CONFIG=${FEEDCASE_CONFIG:-$REPO/config/case_v3_storeB.toml}
ROOT=$(sed -n 's/^root *= *"\(.*\)"/\1/p' "$CONFIG" | head -1)
L=${ROOT:?no root in $CONFIG}/log/sge
mkdir -p "$L"
# names of this stream's history jobs still in the queue
QUEUE=$(qstat -xml -u "$USER" | sed -n 's/.*<JB_name>\(imgw_[dh][am]*_[0-9]*\)<.*/\1/p')
PREV=$(echo "$QUEUE" | tail -n 1)

sub() {     # sub NAME command options...: one job, after the previous one; AGAIN=1: also if it is done
  local name=$1
  shift
  if [ -z "$AGAIN" ] && grep -hs "end: exit" "$L/$name.log" | tail -n 1 | grep -q "exit 0$"; then
    echo "$name: done"; return
  fi
  if echo "$QUEUE" | grep -qx "$name"; then echo "$name: in the queue"; return; fi
  AGAIN=1
  if [ -n "$DRY" ]; then echo "$name: feedcase $*"; return; fi
  qsub -p -100 -N "$name" ${PREV:+-hold_jid "$PREV"} -v "FEEDCASE_REPO=$REPO,FEEDCASE_CONFIG=$CONFIG" \
    -o "$L/$name.log" "$REPO/sge/feedcase_run.sh" "$@"
  PREV=$name
}

K=${WHAT:0:1}
for (( y=Y1; y>=Y0; y-- )); do
  AGAIN=
  sub "imgw_${K}_$y" download --provider imgw --what "$WHAT" --from "$y-01-01" --to "$y-12-31"
  if [ "$WHAT" = hourly ]; then
    sub "imgw_${K}a_$y" aggregate --provider imgw --from "$y-01-01" --to "$((y+1))-01-01"
  fi
  sub "imgw_${K}m_$y" monthly --provider imgw --from "$y-01" --to "$((y+1))-01"
done
