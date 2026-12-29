#!/usr/bin/env bash
# Least-privilege unprivileged R24C native ABI Unix-socket sidecar launcher.
# Mounts ONLY the 5 individual read-only R24C files (never a broad host dir),
# drops all capabilities, uses --network none, --read-only, and no-new-privileges.
set -euo pipefail
umask 077

R24C_DIR="${BEAST_R24C_DIR:-/usr/local/libexec/arda/foedus/gen18/r24}"
SOCK_DIR="${1:?usage: r24c-helper-service.sh <socket_dir> [container_name]}"
NAME="${2:-beast-r24c-helper-$(date +%s)}"
IMAGE="${BEAST_IDE_IMAGE:-beast-native-ide:gen21}"
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

mkdir -p "$SOCK_DIR"
for f in beast_crystal_r24c.py identity_r24c.py libarda_gen18_abi.so libgraph_r24.so split.bin; do
  [[ -r "$R24C_DIR/$f" ]] || { echo "Missing readable R24C artifact: $R24C_DIR/$f" >&2; exit 1; }
done

docker run -d --name "$NAME" \
  --network none \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 32 \
  --memory 128m \
  --cpus 0.5 \
  --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:size=8m,mode=1777 \
  --mount "type=bind,src=$R24C_DIR/beast_crystal_r24c.py,dst=/r24c/beast_crystal_r24c.py,readonly" \
  --mount "type=bind,src=$R24C_DIR/identity_r24c.py,dst=/r24c/identity_r24c.py,readonly" \
  --mount "type=bind,src=$R24C_DIR/libarda_gen18_abi.so,dst=/r24c/libarda_gen18_abi.so,readonly" \
  --mount "type=bind,src=$R24C_DIR/libgraph_r24.so,dst=/r24c/libgraph_r24.so,readonly" \
  --mount "type=bind,src=$R24C_DIR/split.bin,dst=/r24c/split.bin,readonly" \
  --mount "type=bind,src=$REPO_ROOT/app/kernel/crystallis/r24c_helper.py,dst=/r24c_helper.py,readonly" \
  -v "$SOCK_DIR:/r24c-sock" \
  -e BEAST_R24C_DIR=/r24c \
  -e BEAST_R24C_HELPER_SOCKET=/r24c-sock/r24c.sock \
  -e PYTHONDONTWRITEBYTECODE=1 \
  "$IMAGE" python /r24c_helper.py
