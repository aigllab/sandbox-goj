#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

detect_host_cpus() {
  if command -v nproc >/dev/null 2>&1; then
    nproc
  else
    getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2
  fi
}

detect_host_mem_mb() {
  if [[ -r /proc/meminfo ]]; then
    awk '/^MemTotal:/ { printf "%d\n", $2 / 1024; exit }' /proc/meminfo
  else
    echo 2048
  fi
}

set_env_var() {
  local file="$1"
  local key="$2"
  local value="$3"
  if grep -q "^${key}=" "$file"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "$file"
  else
    printf '%s=%s\n' "$key" "$value" >> "$file"
  fi
}

generate_tuned_env() {
  cp .env.example .env
  local cpus mem_mb tier parallelism pre_fork mem_limit shm_size pids_limit output_limit copy_out_limit file_timeout
  cpus=$(detect_host_cpus)
  mem_mb=$(detect_host_mem_mb)

  if (( mem_mb <= 2560 )); then
    tier="2C2G-low-memory"
    parallelism=$(( cpus < 2 ? cpus : 2 ))
    (( parallelism < 1 )) && parallelism=1
    pre_fork=1
    mem_limit="1024m"
    shm_size="128m"
    pids_limit=256
    output_limit="16m"
    copy_out_limit="16m"
    file_timeout="10m"
  elif (( mem_mb <= 6144 )); then
    tier="4G-standard"
    parallelism=$(( cpus > 2 ? cpus - 1 : cpus ))
    (( parallelism > 4 )) && parallelism=4
    (( parallelism < 2 )) && parallelism=2
    pre_fork=2
    mem_limit="2048m"
    shm_size="256m"
    pids_limit=512
    output_limit="32m"
    copy_out_limit="32m"
    file_timeout="15m"
  else
    tier="8G+-high-capacity"
    parallelism=$(( cpus > 2 ? cpus - 1 : cpus ))
    (( parallelism > 8 )) && parallelism=8
    (( parallelism < 2 )) && parallelism=2
    pre_fork=2
    if (( mem_mb >= 12288 )); then
      mem_limit="6144m"
    else
      mem_limit="4096m"
    fi
    shm_size="512m"
    pids_limit=1024
    output_limit="64m"
    copy_out_limit="64m"
    file_timeout="30m"
  fi

  set_env_var .env GOJUDGE_PARALLELISM "$parallelism"
  set_env_var .env GOJUDGE_PRE_FORK "$pre_fork"
  set_env_var .env GOJUDGE_MEM_LIMIT "$mem_limit"
  set_env_var .env GOJUDGE_SHM_SIZE "$shm_size"
  set_env_var .env GOJUDGE_PIDS_LIMIT "$pids_limit"
  set_env_var .env GOJUDGE_OUTPUT_LIMIT "$output_limit"
  set_env_var .env GOJUDGE_COPY_OUT_LIMIT "$copy_out_limit"
  set_env_var .env GOJUDGE_FILE_TIMEOUT "$file_timeout"

  echo "created .env from .env.example (profile=${tier}, cpus=${cpus}, mem=${mem_mb}MiB, parallelism=${parallelism}, mem_limit=${mem_limit})"
}

if [[ ! -f .env ]]; then
  generate_tuned_env
fi

docker compose config --quiet
docker compose build --pull
# Always recreate so a rebuilt image is actually used by the container.
docker compose up -d --wait --wait-timeout 180 --force-recreate
docker compose ps

http_port=$(docker compose port go-judge 5050 2>/dev/null | awk -F: '{print $NF}')
monitor_port=$(docker compose port go-judge 5052 2>/dev/null | awk -F: '{print $NF}')
http_port=${http_port:-5050}
monitor_port=${monitor_port:-5052}

echo
echo "go-judge: http://127.0.0.1:${http_port}"
echo "metrics:  http://127.0.0.1:${monitor_port}/metrics"

if [[ "${SKIP_SMOKE:-0}" != "1" ]]; then
  token=$(sed -n 's/^GO_JUDGE_AUTH_TOKEN=//p' .env | tail -n 1 | tr -d '"' | tr -d "'")
  uv run --project .. python scripts/smoke-test.py \
    --base-url "http://127.0.0.1:${http_port}" \
    --metrics-url "http://127.0.0.1:${monitor_port}/metrics" \
    ${token:+--token "$token"}
fi
