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
python3 "$here/nvidia-inventory.py" > "$state/nvidia.json"
mounts+=(--mount "type=bind,src=$state/nvidia.json,dst=/run/beast-nvidia-listing.json,readonly")
python3 "$here/host-observation.py" > "$state/host.json"
mounts+=(--mount "type=bind,src=$state/host.json,dst=/run/beast-host-observation.json,readonly")
gen21=${BEAST_GEN21_RECORD_DIR:-/var/lib/arda/gen21-baremetal-state}
if [[ -r "$gen21/state.json" && -r /proc/sys/kernel/random/boot_id ]]; then
  mounts+=(--mount "type=bind,src=$gen21,dst=/host-gen21,readonly"
    --mount type=bind,src=/proc/sys/kernel/random/boot_id,dst=/host-boot-id,readonly
    -e BEAST_GEN21_STATE=/host-gen21/state.json -e BEAST_HOST_BOOT_ID=/host-boot-id)
fi
if [[ -n "${BEAST_PROJECTION_ARCHIVE:-}" ]]; then
  mounts+=(--mount "type=bind,src=$BEAST_PROJECTION_ARCHIVE,dst=/projection,readonly" -e BEAST_PROJECTION_ARCHIVE=/projection)
fi
if [[ -n "${BEAST_R24C_SOCKET_DIR:-}" && -d "${BEAST_R24C_SOCKET_DIR}" ]]; then
  mounts+=(--mount "type=bind,src=$BEAST_R24C_SOCKET_DIR,dst=/r24c-sock" -e BEAST_R24C_HELPER_SOCKET=/r24c-sock/r24c.sock)
fi
trust=${BEAST_COMMONS_PUBLIC_TRUST_DIR:-$HOME/GitHub/EdgeK-BEAST/.beast/remote-commons-lab/trust-commons}
if [[ -r "$trust/lattice-trust.yaml" && -r "$trust/lattice-authority.pub.pem" ]]; then
  mkdir "$state/public-trust"
  for file in lattice-trust.yaml lattice-authority.pub.pem arda-appraisal-public.pem commons-trust.yaml commons-artifact-public.pem commons-witness-public.pem; do
    if [[ -r "$trust/$file" ]]; then cp "$trust/$file" "$state/public-trust/"; fi
  done
  mounts+=(--mount "type=bind,src=$state/public-trust,dst=/public-trust,readonly"
    -e BEAST_COMMONS_LATTICE_TRUST_STORE=/public-trust/lattice-trust.yaml
    -e BEAST_COMMONS_REMOTE_ALLOWED_HOSTS=127.0.0.1 -e BEAST_IDE_COMMONS_DISCOVERY=1)
  if [[ -f "$state/public-trust/arda-appraisal-public.pem" ]]; then
    mounts+=(-e BEAST_ARDA_APPRAISAL_PUBLIC_KEY=/public-trust/arda-appraisal-public.pem)
  fi
  if [[ -f "$state/public-trust/commons-trust.yaml" && -f "$state/public-trust/commons-artifact-public.pem" && -f "$state/public-trust/commons-witness-public.pem" ]]; then
    mounts+=(-e BEAST_COMMONS_TRUST_STORE=/public-trust/commons-trust.yaml)
  fi
fi
name=beast-native-ide-${state##*.}
nohup node "$here/local-models.cjs" "$state/socket/local-models.sock" </dev/null > "$state/models.log" 2>&1 &
models_pid=$!
nohup node "$here/workspace-trust.cjs" "$state/socket/workspace-trust.sock" "$state" </dev/null > "$state/trust.log" 2>&1 &
trust_pid=$!
mounts+=(-e BEAST_IDE_WORKSPACE_TRUST=1)
nohup node "$here/commons-bridge.cjs" "$state/socket" </dev/null > "$state/commons.log" 2>&1 &
commons_pid=$!
nim_pid=
if [[ ${BEAST_IDE_NVIDIA_HOSTED:-0} == 1 ]]; then
  PYTHONPATH="$here/../.." python3 - "$state/nvidia.json" > "$state/chat-models.json" <<'PYMODELS'
import json
import sys
from app.kernel.compute.workstation_nim import CHAT_MODELS
with open(sys.argv[1]) as listing:
    print(json.dumps(sorted(CHAT_MODELS.intersection(json.load(listing).get("ids", [])))))
PYMODELS
  openssl rand -hex 32 > "$state/nim-token"
  mounts+=(--mount "type=bind,src=$state/nim-token,dst=/run/beast-nim-relay-token,readonly")
  nohup node "$here/nvidia-chat.cjs" "$state/socket/nvidia-chat.sock" "$state/nim-token" "$state/chat-models.json" </dev/null > "$state/nim.log" 2>&1 &
  nim_pid=$!
fi
trap 'kill "$trust_pid" ${nim_pid:+"$nim_pid"} "$commons_pid" "$models_pid" 2>/dev/null || true' EXIT
for _ in {1..50}; do
  [[ -S "$state/socket/workspace-trust.sock" && -S "$state/socket/local-models.sock" && -S "$state/socket/commons-8113.sock" && ( -z "$nim_pid" || -S "$state/socket/nvidia-chat.sock" ) ]] && break
  sleep .1
done
[[ -S "$state/socket/workspace-trust.sock" && -S "$state/socket/local-models.sock" && -S "$state/socket/commons-8113.sock" ]]
[[ -z "$nim_pid" || -S "$state/socket/nvidia-chat.sock" ]]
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
( docker wait "$name" >/dev/null && kill "$trust_pid" ${nim_pid:+"$nim_pid"} "$commons_pid" "$models_pid" "$relay" 2>/dev/null ) </dev/null >/dev/null 2>&1 &
trap - EXIT
echo "Open http://127.0.0.1:$port/ide/"
echo "Evidence reader token file: $state/reader"
echo "Stop: kill $relay && docker stop $name"
