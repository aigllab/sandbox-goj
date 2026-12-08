#!/usr/bin/env bash
set -uo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
fail=0

section() { printf '\n== %s ==\n' "$1"; }

section "Docker"
if ! docker info >/dev/null 2>&1; then
  echo "FAIL: docker daemon is not reachable"
  exit 1
fi
docker version --format 'client={{.Client.Version}} server={{.Server.Version}}' 2>/dev/null || true
docker compose version 2>/dev/null || true

section "Container"
container_id=$(docker compose ps -q go-judge 2>/dev/null || true)
if [[ -z "$container_id" ]]; then
  echo "FAIL: Compose service go-judge is not running; run ./scripts/up.sh"
  exit 1
fi
docker compose ps 2>/dev/null || true
health=$(docker inspect "$container_id" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' 2>/dev/null || echo unknown)
echo "health: ${health}"
if [[ "$health" != "healthy" ]]; then
  echo "WARN: container is not healthy"
  fail=1
fi
networks=$(docker inspect "$container_id" --format '{{json .NetworkSettings.Networks}}' 2>/dev/null || echo '{}')
echo "networks: ${networks}"
if [[ "$networks" == "{}" ]]; then
  echo "FAIL: container has no network attachment"
  echo "  fix: docker compose up -d --force-recreate"
  fail=1
fi

section "Ports"
docker compose port go-judge 5050 2>/dev/null || true
docker compose port go-judge 5052 2>/dev/null || true
if command -v ss >/dev/null 2>&1; then
  ss -ltnp 2>/dev/null | grep -E ':(5050|5052)[[:space:]]' || echo "WARN: no listener found on 5050/5052"
fi

http_port=$(docker compose port go-judge 5050 2>/dev/null | awk -F: '{print $NF}')
http_port=${http_port:-5050}
monitor_port=$(docker compose port go-judge 5052 2>/dev/null | awk -F: '{print $NF}')
monitor_port=${monitor_port:-5052}
auth_token=""
if [[ -f .env ]]; then
  auth_token=$(sed -n 's/^GO_JUDGE_AUTH_TOKEN=//p' .env | tail -n 1 | tr -d '"' | tr -d "'")
fi
curl_auth=()
if [[ -n "$auth_token" ]]; then
  curl_auth=(-H "Authorization: Bearer ${auth_token}")
fi

section "HTTP"
if curl -fsS --max-time 5 "${curl_auth[@]}" "http://127.0.0.1:${http_port}/version"; then
  echo
else
  echo "FAIL: GET /version failed"
  fail=1
fi
if curl -fsS --max-time 5 "${curl_auth[@]}" "http://127.0.0.1:${http_port}/config" -o /tmp/go-judge-config.json; then
  uv run --project .. python - <<'PY' || fail=1
import json

with open('/tmp/go-judge-config.json', encoding='utf-8') as handle:
    data = json.load(handle)
runner = data.get('runnerConfig') or {}
print(f"cgroupType={runner.get('cgroupType')} clone3={runner.get('clone3')} fileStorePath={data.get('fileStorePath')}")
if runner.get('cgroupType') != 2:
    print('WARN: cgroup v2 is not active; go-judge may be using a fallback runner')
if runner.get('clone3') is not True:
    print('WARN: clone3 is unavailable; compatibility mode may be in use')
if not data.get('fileStorePath'):
    raise SystemExit('fileStorePath is missing')
PY
else
  echo "FAIL: GET /config failed"
  fail=1
fi
if curl -fsS --max-time 5 "http://127.0.0.1:${monitor_port}/metrics" -o /dev/null; then
  echo "metrics: OK (http://127.0.0.1:${monitor_port}/metrics)"
else
  echo "WARN: metrics endpoint failed"
fi

section "Disk"
docker system df -v 2>/dev/null | head -25 || true

section "Recent logs"
docker compose logs --tail=30 go-judge 2>&1 || true

section "Result"
if [[ "$fail" -eq 0 ]]; then
  echo "OK"
else
  echo "ISSUES FOUND"
  exit 1
fi
