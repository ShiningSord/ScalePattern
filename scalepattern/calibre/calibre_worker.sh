#!/usr/bin/env bash
# Execute one shard. Each case has a separate directory even when top names repeat.
set -euo pipefail
job=$(cd -- "$1" && pwd -P)
binary=$2
if [[ -n ${3:-} ]]; then
    set +u
    source "$3"
    set -u
fi
command -v -- "$binary" >/dev/null
cd -- "$job"
mkdir -p cells
printf 'cell\tstart_utc\tend_utc\texit_code\tcompleted\trulechecks\tresults\tartifacts_complete\n' >status.tsv
while IFS=$'\t' read -r id top target; do
    [[ $id =~ ^[0-9]+$ && $top =~ ^[A-Za-z0-9_.$?-]+$ && $target =~ ^[A-Za-z0-9_.-]+$ ]]
    dir="$job/cells/$id"
    mkdir -- "$dir"
    cat >"$dir/run.drc" <<EOF
LAYOUT PATH "$job/gds/$id.gds"
LAYOUT PRIMARY "$top"
LAYOUT SYSTEM GDSII
DRC RESULTS DATABASE "$top.OUT" ASCII
DRC CELL NAME YES CELL SPACE XFORM
DRC SUMMARY REPORT "$top.SUM" HIER
VIRTUAL CONNECT COLON NO
VIRTUAL CONNECT REPORT NO
DRC ICSTATION YES
DRC SELECT CHECK $target
INCLUDE "$job/deck/input.drc"
EOF
    start=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    rc=0
    (cd -- "$dir" && "$binary" -drc -hier run.drc) >"$dir/drc.log" 2>&1 || rc=$?
    end=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    completed=no
    if grep -q 'CALIBRE::DRC-H COMPLETED' "$dir/drc.log"; then completed=yes; fi
    artifacts=no
    if [[ -f "$dir/$top.OUT" && -s "$dir/$top.SUM" ]]; then artifacts=yes; fi
    checks=$(sed -n 's/.*TOTAL RULECHECKS EXECUTED = \([0-9][0-9]*\).*/\1/p' "$dir/drc.log" | tail -1)
    hits=$(sed -n 's/.*TOTAL RESULTS GENERATED = \([0-9][0-9]*\).*/\1/p' "$dir/drc.log" | tail -1)
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$id" "$start" "$end" "$rc" "$completed" "${checks:-0}" "${hits:-0}" "$artifacts" >>status.tsv
done <cases.tsv
