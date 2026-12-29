#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
cd "$root"
expected=sha256:717342f5e343e6e5fe1d8db913fd6f136804904d7e9274d8e3f04d76c002a092
actual=$(docker image inspect beast-ide-research:opus-c669e50a --format '{{.Id}}')
[[ "$actual" == "$expected" ]] || { echo 'Installed native image differs from the approved OPUS base' >&2; exit 1; }
ctx=$(mktemp -d)
trap 'rm -r "$ctx"' EXIT
mkdir -p "$ctx"/{evidence,desktop-ide/renderer,desktop-ide/node_modules/monaco-editor}
cp desktop-ide/native/{Dockerfile,opus-ide.patch,model_socket.py} "$ctx/"
cp -a --parents app/routes/{native_ide.py,ide_faculty_surfaces.py,phase_evidence.py,phase-receipts.json,kernel-experiment-readings.json,r7-pinned-placement.jsonl,ide_support/integration_catalog.py,ide_support/integration_receipts} "$ctx/"
cp -a evidence/{forge_kv,grand_closure,high_velocity_fabric} "$ctx/evidence/"
cp -a desktop-ide/renderer/{index.html,js,css,assets} "$ctx/desktop-ide/renderer/"
# Use the locked npm distribution and verify it before extracting browser assets.
python3 - "$ctx" <<'PY'
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
from urllib.request import urlopen
ctx = Path(sys.argv[1])
pkg = json.loads(Path("desktop-ide/package-lock.json").read_text())["packages"]["node_modules/monaco-editor"]
archive = os.environ.get("BEAST_MONACO_TARBALL")
if archive:
    data = Path(archive).read_bytes()
else:
    with urlopen(pkg["resolved"], timeout=60) as response:
        data = response.read()
algorithm, digest = pkg["integrity"].split("-", 1)
if not hmac.compare_digest(hashlib.new(algorithm, data).digest(), base64.b64decode(digest)):
    raise SystemExit("Monaco distribution differs from package-lock.json")
(ctx / "monaco.tgz").write_bytes(data)
PY
tar -xzf "$ctx/monaco.tgz" -C "$ctx/desktop-ide/node_modules/monaco-editor" --strip-components=1 package/min/vs package/LICENSE
rm "$ctx/monaco.tgz"
docker build --network none --label "org.opencontainers.image.revision=$(git rev-parse HEAD)" -t "${BEAST_IDE_IMAGE:-beast-native-ide:gen21}" "$ctx"
