"""IDE read models and static client served by the same BEAST gateway."""
import asyncio
import logging
import time
import json
import os
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

router = APIRouter()
ROOT = Path(__file__).resolve().parents[2]


@router.get("/edgek/ide/workstation-capabilities")
def edgek_ide_workstation_capabilities():
    """Read the capability inventory supplied by the isolated desktop review launcher."""
    source = os.getenv("BEAST_IDE_CAPABILITY_RECEIPT")
    if source:
        try:
            data = json.loads(Path(source).read_bytes())
            if data["source"] == "workstation_launch_probe" and data["ok"] is True and data["summary"]["total"] > 0:
                return data
        except (OSError, ValueError, KeyError, TypeError):
            pass
    raise HTTPException(status_code=503, detail="No workstation capability probe was supplied")


@router.get("/edgek/ide/phase-evidence")
def edgek_ide_phase_evidence():
    from app.routes.phase_evidence import phase_evidence
    return phase_evidence(ROOT / "evidence")


@router.get("/edgek/ide/pressure")
def edgek_ide_pressure():
    """Gateway-visible Linux PSI 'some' over the previous ten seconds, in percent."""
    from math import isfinite
    values = {}
    for resource in ("cpu", "memory", "io"):
        try:
            lines = (Path("/proc/pressure") / resource).read_text().splitlines()
            some = next(line for line in lines if line.startswith("some "))
            fields = dict(field.split("=", 1) for field in some.split()[1:])
            value = float(fields["avg10"])
            values[resource] = value if isfinite(value) and 0 <= value <= 100 else None
        except (OSError, StopIteration, ValueError, KeyError):
            values[resource] = None
    return {"source": "/proc/pressure", "scope": "gateway-visible", "some_avg10_percent": values}


@router.get("/edgek/ide/gen21-observation")
def gen21_observation():
    # Operator-selected read-only host records. This endpoint grants no capability.
    try:
        record = json.loads(Path(os.environ["BEAST_GEN21_STATE"]).read_bytes())
        boot = Path(os.environ["BEAST_HOST_BOOT_ID"]).read_text().strip()
        captured_boot = record["05_gen21_boot_id"]
        fields = {key: record[key] for key in
                  ("candidate_digest", "gen21_manifest_id", "05_gate3_stamp", "05_verdict")}
        if not boot or not captured_boot or not all(isinstance(v, str) and v for v in fields.values()):
            raise ValueError("Incomplete host observation")
    except (KeyError, OSError, ValueError, TypeError):
        raise HTTPException(503, "GEN21 host observation unavailable")
    return {"source": "gen21-baremetal-state", **fields, "same_boot": captured_boot == boot}


@router.get("/edgek/ide/hosted-models")
def hosted_models():
    catalog = json.loads((ROOT / "desktop-ide/renderer/assets/hosted-models.json").read_bytes())
    try:
        nvidia = json.loads(Path("/run/beast-nvidia-listing.json").read_bytes())
    except (OSError, ValueError):
        nvidia = {"status": "account listing unavailable"}
    catalog["providers"]["NVIDIA NIM"]["account_listing"] = nvidia
    return catalog


@router.get("/edgek/ide/host-observation")
def host_observation():
    try:
        capture = json.loads(Path("/run/beast-host-observation.json").read_bytes())
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if capture["boot"] != boot:
            raise ValueError("host boot changed")
    except (KeyError, OSError, ValueError):
        raise HTTPException(503, "Matching workstation observation unavailable")
    return capture


@router.get("/edgek/ide/commons-observations")
def commons_observations(request: Request):
    return getattr(request.app.state, "ide_commons", {"managed": False})


async def observe_commons(app):
    from app.main import remote_commons_gateway
    origins = tuple(f"http://127.0.0.1:{port}" for port in (8111, 8112, 8113))
    while True:
        try:
            packet = await remote_commons_gateway.discover_origins(origins, source="static_seed", auto_register=True)
            rows = []
            for result in packet["results"]:
                candidate = result.get("candidate") or {}
                rows.append({"origin":candidate.get("origin") or result.get("origin"),
                             "node_id":candidate.get("node_id"), "admission":result.get("admission"),
                             "error":result.get("error") or (candidate.get("trust") or {}).get("error")})
            app.state.ide_commons = {"managed":True, "checked_at":time.time(), "observations":rows}
        except Exception:
            logging.getLogger(__name__).exception("Commons workstation observation failed")
            app.state.ide_commons = {"managed":True, "checked_at":time.time(), "error":"Discovery unavailable"}
        await asyncio.sleep(120)


async def native_trust(mode=None):
    if os.getenv("BEAST_IDE_WORKSPACE_TRUST") != "1":
        raise HTTPException(503, "Native workspace trust host unavailable")
    transport = httpx.AsyncHTTPTransport(uds="/socket/workspace-trust.sock")
    try:
        async with httpx.AsyncClient(transport=transport, timeout=2) as client:
            result = await (client.post(f"http://trust/{mode}") if mode else client.get("http://trust/"))
            result.raise_for_status()
            receipt = result.json()
            if receipt["workspaceRoot"] != str(ROOT) or receipt["mode"] not in {"trusted", "restricted"}:
                raise ValueError("Invalid workspace trust receipt")
            return receipt
    except (httpx.HTTPError, ValueError, KeyError):
        raise HTTPException(503, "Native workspace trust host unavailable")


@router.get("/edgek/ide/workspace-trust")
async def get_workspace_trust():
    return await native_trust()


@router.post("/edgek/ide/workspace-trust")
async def set_workspace_trust(request: Request, payload: dict):
    if request.headers.get("origin") != "http://" + request.headers.get("host", ""):
        raise HTTPException(403, "Same-origin workstation decision required")
    if request.headers.get("x-beast-workspace-decision") != "explicit":
        raise HTTPException(403, "Explicit workspace decision required")
    if payload.get("workspaceRoot") != str(ROOT) or payload.get("mode") not in ("trusted", "restricted"):
        raise HTTPException(400, "Select the current native workspace")
    return await native_trust(payload["mode"])


def install_native_ide(app):
    if Path("/run/beast-nim-relay-token").is_file() or os.getenv("BEAST_IDE_WORKSPACE_TRUST") == "1":
        from starlette.middleware.trustedhost import TrustedHostMiddleware
        from starlette.responses import PlainTextResponse

        class WorkstationOrigin:
            def __init__(self, app):
                self.app = app

            async def __call__(self, scope, receive, send):
                if scope["type"] == "http":
                    headers = dict(scope["headers"])
                    origin = headers.get(b"origin")
                    if origin and origin != b"http://" + headers.get(b"host", b""):
                        return await PlainTextResponse("Workstation origin required", 403)(scope, receive, send)
                    path = scope["path"].rstrip("/")
                    guarded = any(path == prefix or path.startswith(prefix + "/") for prefix in (
                        "/edgek/agent-runs", "/edgek/ide/agent-sessions"))
                    if guarded and os.getenv("BEAST_IDE_WORKSPACE_TRUST") == "1":
                        from starlette.datastructures import QueryParams
                        query = QueryParams(scope["query_string"])
                        recovery = query.get("auto_recover", "").lower() in {"true", "1", "yes", "on", "t", "y"}
                        mutation = scope["method"] not in {"GET", "HEAD", "OPTIONS"} and not path.endswith("/cancel")
                        if mutation or recovery or path.endswith("/run-events"):
                            try:
                                receipt = await native_trust()
                            except HTTPException as error:
                                return await PlainTextResponse(error.detail, error.status_code)(scope, receive, send)
                            if receipt["mode"] != "trusted":
                                return await PlainTextResponse("Trust this workspace before running Agent Coder", 403)(scope, receive, send)
                return await self.app(scope, receive, send)

        app.add_middleware(WorkstationOrigin)
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"])
    if os.getenv("BEAST_IDE_COMMONS_DISCOVERY") == "1":
        @app.on_event("startup")
        async def start_discovery():
            app.state.ide_commons = {"managed":True, "observations":[]}
            app.state.ide_commons_task = asyncio.create_task(observe_commons(app))

        @app.on_event("shutdown")
        async def stop_discovery():
            app.state.ide_commons_task.cancel()
            await asyncio.gather(app.state.ide_commons_task, return_exceptions=True)

    app.include_router(router)
    desktop = ROOT / "desktop-ide"
    renderer = desktop / "renderer"
    if not (renderer / "index.html").is_file():
        return

    @app.get("/ide/", include_in_schema=False)
    def ide_home():
        return RedirectResponse("/ide/renderer/index.html")

    @app.get("/ide/renderer/index.html", include_in_schema=False)
    def ide_index():
        return FileResponse(renderer / "index.html", headers={"Cache-Control": "no-cache"})

    for directory in ("css", "js", "assets"):
        app.mount(f"/ide/renderer/{directory}", StaticFiles(directory=renderer / directory),
                  name=f"ide-{directory}")
    monaco = desktop / "node_modules/monaco-editor/min/vs"
    if monaco.is_dir():
        app.mount("/ide/node_modules/monaco-editor/min/vs", StaticFiles(directory=monaco),
                  name="ide-monaco")
