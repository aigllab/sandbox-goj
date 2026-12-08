#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "created .env from .env.example"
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
