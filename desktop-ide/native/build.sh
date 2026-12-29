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
cp -a --parents app/kernel/agents/run_store.py app/cli/api.py app/kernel/compute/{ide_model_inventory,nim_picker,workstation_nim}.py app/routes/ide_context.py app/routes/ide_routes/{agent_runs,agent_sessions,agent_run_stream}.py "$ctx/"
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
mkdir -p "$ctx/tooling"
cp desktop-ide/native/tools/{package.json,package-lock.json} "$ctx/tooling/"
npm ci --prefix "$ctx/tooling" --ignore-scripts --no-audit --no-fund
python3 -m pip download --disable-pip-version-check --only-binary=:all: --no-deps --dest "$ctx" ruff==0.14.10
(cd "$ctx" && echo "59aabd2e2c4fd614d2862e7939c34a532c04f1084476d6833dddef4afab87e9f  ruff-0.14.10-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl" | sha256sum -c -)
docker build --network none --label "org.opencontainers.image.revision=$(git rev-parse HEAD)" -t "${BEAST_IDE_IMAGE:-beast-native-ide:gen21}" "$ctx"
