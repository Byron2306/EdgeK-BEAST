import json
from pathlib import Path

def _read_renderer_js() -> str:
    app_js = Path("desktop-ide/renderer/app.js")
    if app_js.is_file():
        return app_js.read_text(encoding="utf-8")
    js_root = Path("desktop-ide/renderer/js")
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(js_root.rglob("*.js")))


def _read_ide_routes() -> str:
    parts = [Path("app/routes/ide.py"), Path("app/routes/agent_runs.py")]
    ctx = Path("app/routes/ide_context.py")
    if ctx.is_file():
        parts.append(ctx)
    for dname in ("app/routes/ide_routes", "app/routes/ide_support"):
        d = Path(dname)
        if d.is_dir():
            parts.extend(sorted(d.rglob("*.py")))
    return "\n".join(p.read_text(encoding="utf-8") for p in parts if p.is_file())


def _read_desktop_main() -> str:
    parts = [Path("desktop-ide/main.js")]
    main_dir = Path("desktop-ide/main")
    if main_dir.is_dir():
        parts.extend(sorted(main_dir.rglob("*.js")))
    return "\n".join(p.read_text(encoding="utf-8") for p in parts if p.is_file())



def test_desktop_ide_manifest_declares_installable_shell():
    manifest = json.loads(Path("desktop-ide/package.json").read_text(encoding="utf-8"))

    assert manifest["name"] == "beast-desktop-ide"
    assert manifest["main"] == "main.js"
    assert manifest["build"]["appId"] == "ai.edgek.beast.ide"
    assert "package:linux" in manifest["scripts"]
    assert "smoke" in manifest["scripts"]
    assert "smoke:launch" in manifest["scripts"]
    assert "smoke-desktop-ide.js" in manifest["scripts"]["smoke"]
    assert "launch-smoke-desktop-ide.js" in manifest["scripts"]["smoke:launch"]
    assert "electron" in manifest["devDependencies"]
    assert "monaco-editor" in manifest["dependencies"]
    assert "node_modules/monaco-editor/min/vs/**" in manifest["build"]["files"]
    assert "scripts/**" in manifest["build"]["files"]


def test_desktop_ide_starts_or_attaches_to_beast_gateway():
    main = _read_desktop_main()
    preload = Path("desktop-ide/preload.js").read_text(encoding="utf-8")
    gateway_host = Path("desktop-ide/main/gateway-host.js").read_text(encoding="utf-8")
    ipc_registry = Path("desktop-ide/main/ipc-registry.js").read_text(encoding="utf-8")
    workspace_file_host = Path("desktop-ide/main/workspace-file-host.js").read_text(encoding="utf-8")
    window_host = Path("desktop-ide/main/window-host.js").read_text(encoding="utf-8")
    diagnostics_host = Path("desktop-ide/main/desktop-diagnostics-host.js").read_text(encoding="utf-8")
    workspace_state_host = Path("desktop-ide/main/workspace-state-host.js").read_text(encoding="utf-8")

    # Current architecture: service registry gateway + local IDE mode fallback
    assert "serviceRegistryGateway" in main
    assert "createGatewayHost" in main
    assert "serviceRegistryGateway" in gateway_host
    assert "localIdeMode" in gateway_host
    assert "enterLocalIdeMode" in gateway_host
    assert "gatewayLog" in gateway_host
    assert "appendLog" in gateway_host
    assert "gatewayProcess" in gateway_host
    assert "gatewayUrl" in gateway_host
    assert "configuredGatewayUrl" in gateway_host
    assert "gatewayStartupPromise" in gateway_host
    assert "authoritativeGatewayUrl" in gateway_host
    assert "lastGatewayCommand" in gateway_host

    # Gateway capability health checks
    assert "gatewayCapabilityHealth" in gateway_host
    assert "findCompatibleGateway" in gateway_host
    assert "gatewayHealth" in gateway_host
    assert "resolveRepoRoot" in main
    assert "resolveBeastPython" in main

    # Local IDE mode fallback when gateway unavailable
    assert "localIdeMode" in gateway_host
    assert "enterLocalIdeMode" in gateway_host
    assert "gateway unavailable" in gateway_host

    # Workspace and file operations (in workspace-file-host and ipc-registry)
    assert "workspaceFileCandidates" in main
    assert "readWorkspaceFile" in main
    assert "beast:list-files" in ipc_registry
    assert "beast:read-file" in ipc_registry
    assert "beast:file-operation" in ipc_registry
    assert "beast:open-workspace-window" in ipc_registry
    assert "beast:release-readiness" in ipc_registry
    assert "beast:tooling-snapshot" in ipc_registry
    assert "beast:system-snapshot" in ipc_registry

    # App windows and version (in window-host and main)
    assert "appWindows" in window_host
    assert "getAppWindows" in window_host
    assert "getWindowCount" in window_host
    assert "windowId" in window_host
    assert "BrowserWindow.getFocusedWindow" in window_host
    assert "localReleaseReadiness" in diagnostics_host
    assert "localToolingSnapshot" in diagnostics_host
    assert "syntaxCheckFile" in diagnostics_host
    assert "runDesktopScript" in diagnostics_host
    assert "mutateWorkspaceFile" in ipc_registry
    assert "safeWorkspacePath" in main
    assert "beast:open-gateway" in ipc_registry
    assert "beast:choose-workspace" in ipc_registry
    assert "activeWorkspaceRoot" in workspace_state_host
    assert "getActiveWorkspaceRoot" in workspace_state_host
    assert "activeWorkspaceRoot || repoRoot" in workspace_state_host
    assert "BEAST_ACTIVE_WORKSPACE" in workspace_state_host
    assert "DESKTOP_IDE_VERSION" in main
    assert "beast:desktop-version" in window_host
    assert "desktopVersion" in window_host
    assert "rendererPath" in window_host
    assert "onDesktopVersion" in preload

    # Preload IPC
    assert "listFiles" in preload
    assert "readFile" in preload
    assert "fileOperation" in preload
    assert "openWorkspaceWindow" in preload
    assert "releaseReadiness" in preload
    assert "toolingSnapshot" in preload
    assert "systemSnapshot" in preload
    assert "openGateway" in preload

    # Doctor and system actions (IPC handlers in ipc-registry)
    assert "beast:restart-gateway" in ipc_registry
    assert "beast:release-readiness" in ipc_registry

    # Gateway host specific checks
    assert "serviceRegistryGateway" in gateway_host
    assert "serviceRegistryPort" in gateway_host
    assert "readServiceRegistry" in gateway_host
    assert "services.yaml" in gateway_host
    assert ".byron" in gateway_host

    # Workspace file host
    assert "createWorkspaceFileHost" in workspace_file_host
    assert "workspaceFileCandidates" in workspace_file_host
    assert "readWorkspaceFile" in workspace_file_host

    # Window host
    assert "appWindows" in window_host
    assert "getAppWindows" in window_host
    assert "getWindowCount" in window_host

    # Desktop diagnostics host
    assert "localReleaseReadiness" in diagnostics_host
    assert "localToolingSnapshot" in diagnostics_host
    assert "localSystemSnapshot" in diagnostics_host
    assert "resolveBeastPython" in diagnostics_host
    assert "syntaxCheckFile" in diagnostics_host


def test_terminal_chat_uses_desktop_gateway_stream_bridge():
    js = Path("desktop-ide/renderer/js/beast-terminal-tooling-doctor-bridge.js").read_text(encoding="utf-8")

    # Current implementation has execute, refreshTooling, refreshDoctor, restartGateway, copyDoctorReport
    assert "async function execute" in js
    assert "async function refreshTooling" in js
    assert "async function refreshDoctor" in js
    assert "async function restartGateway" in js
    assert "async function copyDoctorReport" in js
    assert "gatewayUrl" in js
    assert "fetchJson" in js
    assert "EventSource" in js  # Used for terminal streaming


def test_desktop_ide_renderer_uses_tui_workflow_surfaces():
    html = Path("desktop-ide/renderer/index.html").read_text(encoding="utf-8")
    js = _read_renderer_js()

    assert "BEAST" in html
    assert "js/beast-phase9-app.js" in html
    assert "js/beast-command-palette.js" in html
    for surface in (
        "beast-workspace-page.js",
        "beast-evidence-page.js",
        "beast-trust-page.js",
        "beast-compute-fabric-page.js",
        "beast-models-page.js",
        "beast-agents-page.js",
    ):
        assert surface in html
    assert "resolveCodingRoute" in js
    assert "BeastRouter" in js
    assert "BeastStore" in js


def test_opcb_dashboard_has_live_store_and_control_contract():
    html = Path("desktop-ide/renderer/index.html").read_text(encoding="utf-8")
    js = _read_renderer_js()

    if Path("desktop-ide/renderer/opcb-live-store.js").is_file():
        live_store = Path("desktop-ide/renderer/opcb-live-store.js").read_text(encoding="utf-8")
        assert 'src="opcb-live-store.js"' in html
        assert "requiredGatewayRoutes" in live_store
    else:
        # Phase 9.1.5 modular store & control plane contract
        store_js = Path("desktop-ide/renderer/js/beast-store.js").read_text(encoding="utf-8")
        assert 'src="js/beast-store.js"' in html
        assert "BeastStore" in store_js
        assert "BeastRuntime" in js
        assert "/edgek/ide/snapshot" in js or "/edgek/ide/system-snapshot" in js or "/edgek/providers/state" in js
        assert "actions/manifest" in js or "/edgek/ide/actions/manifest" in js or "BeastDesktopBridge" in js


def test_desktop_ide_backend_declares_action_manifest():
    routes = _read_ide_routes()
    main_routes = Path("app/main.py").read_text(encoding="utf-8")
    workspace_routes = Path("app/routes/workspace.py").read_text(encoding="utf-8")
    beast_cli = Path("bin/beast").read_text(encoding="utf-8")
    html = Path("desktop-ide/renderer/index.html").read_text(encoding="utf-8")
    js = _read_renderer_js()

    assert "_ide_action_manifest" in routes
    assert '"/edgek/ide/actions/manifest"' in routes
    assert '"/edgek/ide/actions/plan"' in routes
    assert "beast_ide_action_manifest" in routes
    assert "beast_ide_action_plan" in routes
    assert "direct_mutation_allowed" in routes
    assert "terminal_execution_requires_safety_governor" in routes
    assert "desktop_smoke_passed" in routes
    assert "subprocess.run" in routes
    assert "smoke-desktop-ide.js" in routes
    assert "terminal_maturity_controls_present" in routes
    assert "desktop_launch_smoke_passed" in routes
    assert '"/edgek/ide/text-search"' in routes
    assert '"/edgek/ide/worktree-mission/diff"' in routes
    assert "workspace_persistence_controls_present" in routes
    assert "sourceplan.apply" in routes
    assert "editor.save_sourceplan" in routes
    assert "editor.revert_buffer" in routes
    assert "editor.reload_file" in routes
    assert "terminal.execute" in routes
    assert "terminal.stream" in routes
    assert '"/edgek/ide/terminal/stream"' in routes
    assert '"/edgek/ide/code-intel"' in routes
    assert "beast_ide_code_intel" in routes
    assert "BEAST" in html
    assert "BeastDesktopBridge" in js
    assert workspace_routes and main_routes and beast_cli


def test_desktop_agent_context_does_not_fake_truncated_code_blocks():
    js = _read_renderer_js()

    assert "...[selection truncated by BEAST Desktop]" not in js
    assert "selection.selected.slice(0, 4000)" not in js
    assert (
        ("BEAST Desktop did not inline this selection" in js and "large selection referenced, not inlined" in js)
        or ("context-manifest" in js or "withheld" in js)
    )


def test_desktop_ide_backend_uses_request_base_url_for_live_routes():
    route_source = _read_ide_routes()

    assert "Request" in route_source
    assert "_request_base_url(request)" in route_source
    assert "http://gateway-local" not in route_source
    assert ("context_files: List[str] | None = None" in route_source or "context_files:" in route_source)


def test_pair_programmer_refreshes_live_provider_route_before_starting():
    ai_root = Path("desktop-ide/renderer/js/ai")
    js = "\n".join(
        [Path("desktop-ide/renderer/js/beast-ai-coding.js").read_text(encoding="utf-8")]
        + [p.read_text(encoding="utf-8") for p in sorted(ai_root.glob("*.js"))]
    )
    page = Path("desktop-ide/renderer/js/pages/beast-workspace-page.js").read_text(encoding="utf-8")
    css = Path("desktop-ide/renderer/css/beast-production.css").read_text(encoding="utf-8")
    routes = _read_ide_routes()

    # Live provider route refresh & escalation contract
    assert "resolveCodingRoute" in js
    assert "window.BeastModelAgentBridge?.refreshModels" in js or "window.BeastModelAgentBridge.refreshModels" in js
    assert "'/edgek/providers/state'" in js
    assert "providerStateRoute" in js
    assert "row.id === 'nvidia_nim'" in js
    assert "resolveSemanticEscalationRoute" in js or "Recovered live provider route" in js
    assert "let route = await resolveCodingRoute" in js or "const route = await resolveCodingRoute" in js
    assert "function appendTurn" in js
    assert "function narrationFromTurn" in js
    assert "function runDoneSentence" in js
    assert "Recovery is waiting for your review. No files changed." in js
    assert "narrating:shouldNarrate" in js
    assert "content:message.content" in js
    assert "appendAssistant(" in js
    assert "BeastWorkspacePage" in page
    assert css
    # Backend agent-run verification & approval boundary
    assert '"/edgek/ide/agent-sessions/verify-sourceplan"' in routes
    assert "_validate_agent_sourceplan(" in routes
    assert "non_mutating_requests" in routes
    assert "run only after operator approval" in routes


def test_desktop_status_reports_runtime_stack_health():
    main = _read_desktop_main()
    beast_cli = Path("bin/beast").read_text(encoding="utf-8")
    app_main = Path("app/main.py").read_text(encoding="utf-8")

    assert "function serviceRegistryPort" in main
    assert "async function runtimeStackHealth" in main
    assert "`${baseUrl}/proxy/health`" in main
    assert "`${baseUrl}/edgek/providers/state`" in main
    assert "name:'mcp_http'" in main
    assert "name:'litellm'" in main
    assert "name:'nginx'" in main
    assert ("const runtimeStack = await runtimeStackHealth" in main or "await gatewayHost.runtimeStackHealth(" in main)
    assert "runtimeStack," in main
    assert "'--gateway-port', String(registryGatewayPort)" in main
    assert "'--mcp-port', String(registryMcpPort)" in main
    assert "'--nginx-port', String(registryNginxPort)" in main
    assert "['gateway', 'proxy', 'litellm', 'ollama', 'nginx', 'desktop_contract']" in main
    assert 'url_ready(f"http://127.0.0.1:{nginx_port}/health"' in beast_cli
    assert 'default=8765' in beast_cli
    assert "nginx is running but is not serving the BEAST health route" in beast_cli
    assert '@app.get("/mcp/health")' in app_main
    assert "edgek-beast-mcp-gateway" in app_main
    assert "ensure_stack" in beast_cli
    assert "command_heal(argparse.Namespace" in beast_cli
    assert 'mcp_port=registry_service_port("mcp_http", 8765)' in beast_cli
