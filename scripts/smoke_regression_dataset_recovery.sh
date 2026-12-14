#!/usr/bin/env bash
set -Eeuo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd -- "$script_dir/.." && pwd)"
temp_root="${TMPDIR:-/tmp}"
mkdir -p -- "$temp_root"
artifact_dir="$(mktemp -d "$temp_root/smoke-regression-dataset-recovery.XXXXXX")"
export SMOKE_ARTIFACT_DIR="$artifact_dir"
export SMOKE_REPO_ROOT="$repo_root"
export PYTHONUNBUFFERED=1

write_exit_code() {
    local status=$?
    printf '%s\n' "$status" > "$artifact_dir/exit-code.txt"
    printf 'Artifacts: %s\nExit code: %s\n' "$artifact_dir" "$status"
}
trap write_exit_code EXIT

mkdir -p -- "$artifact_dir/config" "$artifact_dir/evidence" "$artifact_dir/logs" \
    "$artifact_dir/input" "$artifact_dir/results" "$artifact_dir/repair-datasets"

uv run --with playwright python "$script_dir/smoke_regression_dataset.py" 2>&1 | tee "$artifact_dir/logs/run.log"
