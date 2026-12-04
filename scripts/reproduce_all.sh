#!/usr/bin/env bash
set -euo pipefail
invocation_dir=$PWD
cd -- "$(dirname -- "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
python_bin=${PYTHON:-python3}
full=false
workers=1
run_calibre=false
deck=
oracle=false
ssh_host=
while (( $# )); do
    case "$1" in
        --full-solve) full=true; shift ;;
        --workers) workers=${2:?--workers requires a positive integer}; shift 2 ;;
        --calibre) run_calibre=true; shift ;;
        --calibre-deck) deck=${2:?--calibre-deck requires a path}; run_calibre=true; shift 2 ;;
        --boundary-oracle) oracle=true; run_calibre=true; shift ;;
        --ssh-host) ssh_host=${2:?--ssh-host requires a destination}; run_calibre=true; shift 2 ;;
        -h|--help)
            echo "Usage: scripts/reproduce_all.sh [--full-solve] [--workers N] [--calibre [--calibre-deck FILE] [--ssh-host HOST] [--boundary-oracle]]"
            exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done
[[ $workers =~ ^[1-9][0-9]*$ ]] || { echo "Expected a positive worker count" >&2; exit 2; }
echo "==> [1/3] Unpacking and verifying 41,322 ASAP7 GDSII layouts..."
"$python_bin" -B scripts/unpack_gds.py
echo "==> [2/3] Running live exact integer CP-SAT (K=10) smoke solve and signature checks..."
"$python_bin" -B scripts/run_cpsat_to_gds.py --k 10 --smoke --workers "$workers" --verify-signatures
if [[ $full == true ]]; then
    echo "==> [2b] Re-solving all 700 saved ASAP7 SSPs at K=10..."
    "$python_bin" -B scripts/run_cpsat_to_gds.py --k 10 --all --workers "$workers"
fi
echo "==> [3/3] Recomputing ASAP7 metrics and checking Table I-II, Fig. 9-15, tokens, and controls..."
"$python_bin" -B scripts/reproduce_asap7_tables.py --check
if [[ $run_calibre == true ]]; then
    echo "==> [Optional] Running live Calibre Golden / ±1 DBU verification..."
    args=()
    if [[ -n $deck ]]; then
        if [[ $deck != /* ]]; then deck="$invocation_dir/$deck"; fi
        args+=(--deck "$deck")
    fi
    if [[ -n $ssh_host ]]; then args+=(--ssh-host "$ssh_host"); fi
    if [[ $oracle == true ]]; then args+=(--boundary-oracle); fi
    "$python_bin" -B scripts/run_calibre_verify.py ${args[@]+"${args[@]}"}
fi
