#!/usr/bin/env bash
# Starts an isolated native gateway on a Unix socket, with a loopback TCP relay for the browser.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
state=$(mktemp -d "${TMPDIR:-/tmp}/beast-native-ide.XXXXXXXX")
mkdir "$state/socket"
node "$here/probe.cjs" > "$state/capabilities.json"
openssl rand -hex 32 > "$state/reader"
export BEAST_EVIDENCE_READER_TOKEN
BEAST_EVIDENCE_READER_TOKEN=$(<"$state/reader")
tmpfs=()
for dir in /review/data /review/.beast /review/app/data /review/app/.beast /review/logs /review/benchmarks/results /state /tmp; do
  tmpfs+=(--tmpfs "$dir:size=48m,mode=1777")
done
mounts=()
gen21=${BEAST_GEN21_RECORD_DIR:-/var/lib/arda/gen21-baremetal-state}
if [[ -r "$gen21/state.json" && -r /proc/sys/kernel/random/boot_id ]]; then
  mounts+=(--mount "type=bind,src=$gen21,dst=/host-gen21,readonly"
    --mount type=bind,src=/proc/sys/kernel/random/boot_id,dst=/host-boot-id,readonly
    -e BEAST_GEN21_STATE=/host-gen21/state.json -e BEAST_HOST_BOOT_ID=/host-boot-id)
fi
if [[ -n "${BEAST_PROJECTION_ARCHIVE:-}" ]]; then
  mounts+=(--mount "type=bind,src=$BEAST_PROJECTION_ARCHIVE,dst=/projection,readonly" -e BEAST_PROJECTION_ARCHIVE=/projection)
fi
name=beast-native-ide-${state##*.}
nohup node "$here/local-models.cjs" "$state/socket/local-models.sock" </dev/null > "$state/models.log" 2>&1 &
models_pid=$!
trap 'kill "$models_pid" 2>/dev/null || true' EXIT
for _ in {1..50}; do
  [[ -S "$state/socket/local-models.sock" ]] && break
  sleep .1
done
[[ -S "$state/socket/local-models.sock" ]]
docker run -d --name "$name" --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --health-cmd="python -c \"import httpx; httpx.Client(transport=httpx.HTTPTransport(uds='/socket/gateway.sock')).get('http://localhost/edgek/root-info').raise_for_status()\"" \
  --health-interval=15s --health-timeout=5s --health-start-period=15s --health-retries=3 \
  --pids-limit 160 --memory 1152m --cpus 2 --user "$(id -u):$(id -g)" "${tmpfs[@]}" "${mounts[@]}" \
  -v "$state/socket:/socket" -v "$state/capabilities.json:/run/beast-capabilities.json:ro" \
  -e BEAST_IDE_CAPABILITY_RECEIPT=/run/beast-capabilities.json -e BEAST_EVIDENCE_READER_TOKEN \
  -e BEAST_R6_STATE_DIR=/state -e BEAST_R6_NATIVE_GRAPH_REVIEW=1 -e OPENBLAS_NUM_THREADS=1 -e PYTHONDONTWRITEBYTECODE=1 \
  "${BEAST_IDE_IMAGE:-beast-native-ide:gen21}" sh -ec 'python desktop-ide/native/model_socket.py & exec python -m uvicorn app.main:app --uds /socket/gateway.sock' > "$state/container"
trap 'docker stop "$name" >/dev/null' ERR
for _ in {1..100}; do
  if curl -fsS --max-time 1 --unix-socket "$state/socket/gateway.sock" http://localhost/edgek/root-info >/dev/null 2>&1; then break; fi
  sleep 0.3
done
curl -fsS --max-time 3 --unix-socket "$state/socket/gateway.sock" http://localhost/ide/renderer/index.html > /dev/null
port=${BEAST_IDE_PORT:-8196}
[[ "$port" =~ ^[0-9]{1,5}$ ]] && (( 10#$port > 0 && 10#$port < 65536 ))
nohup socat "TCP4-LISTEN:$port,bind=127.0.0.1,reuseaddr,fork" "UNIX-CONNECT:$state/socket/gateway.sock" </dev/null > "$state/relay.log" 2>&1 &
relay=$!
sleep 0.2
kill -0 "$relay"
echo "$relay" > "$state/relay.pid"
# Stop both host-side listeners when this particular gateway exits.
( docker wait "$name" >/dev/null && kill "$models_pid" "$relay" 2>/dev/null ) </dev/null >/dev/null 2>&1 &
trap - EXIT
echo "Open http://127.0.0.1:$port/ide/"
echo "Evidence reader token file: $state/reader"
echo "Stop: kill $relay && docker stop $name"
