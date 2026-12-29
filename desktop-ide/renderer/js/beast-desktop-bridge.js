(() => {
  const DEFAULT_GATEWAY = BeastStore.get().connection.gatewayUrl;
  const listeners = { workspace: new Set(), refresh: new Set(), log: new Set() };
  const demoMode = new URLSearchParams(location.search).get('demo') === '1';
  const DEMO_FILES = {
    'src/core/router.py': `from dataclasses import dataclass\n\n@dataclass\nclass RouteDecision:\n    provider: str\n    model: str\n    reason: str\n\ndef choose_route(task: str) -> RouteDecision:\n    \"\"\"Prefer local inference, escalate only when evidence demands it.\"\"\"\n    if len(task) < 240:\n        return RouteDecision('ollama', 'qwen2.5-coder:7b', 'local-first')\n    return RouteDecision('nvidia_nim', 'nemotron', 'complexity escalation')\n`,
    'src/core/evidence_parser.py': `import json\nfrom pathlib import Path\n\ndef parse_evidence(path: Path) -> list[dict]:\n    rows: list[dict] = []\n    for line in path.read_text(encoding='utf-8').splitlines():\n        if not line.strip():\n            continue\n        rows.append(json.loads(line))\n    return rows\n`,
    'src/ui/mission.ts': `export type MissionState = 'idle' | 'working' | 'alert' | 'complete';\n\nexport function missionLabel(state: MissionState): string {\n  return state === 'complete' ? 'CRYSTALLIZED' : state.toUpperCase();\n}\n`,
    'config/beast.yaml': `runtime:\n  local_first: true\n  max_context_files: 64\n  token_budget: 4000\ngovernance:\n  sourceplan_required: true\n  evidence_closure: true\n`,
    'README.md': `# BEAST Editor Cortex\n\nPhase 2 demonstrates multi-tab editing, persistent dirty buffers, governed SourcePlan drafting, diff review, verification, and apply readiness.\n`
  };

  function desktop() { return window.beastDesktop || null; }
  function workspaceRoot() { return BeastStore.get().workspace.root || ''; }

  // Multi-root workspaces, remote editor refs and target-aware saves (restored parity contracts).
  const remotePrefix='beast-remote://';
  function remoteRef(host,path) { return `${remotePrefix}${encodeURIComponent(String(host || ''))}/${encodeURIComponent(String(path || ''))}`; }
  function parseRemoteRef(value) { const text=String(value || '');if(!text.startsWith(remotePrefix))return null;const body=text.slice(remotePrefix.length);const cut=body.indexOf('/');if(cut<1)return null;try{return {host:decodeURIComponent(body.slice(0,cut)),path:decodeURIComponent(body.slice(cut+1))};}catch(_){return null;} }
  function setWorkspaceFolders(folders) { const rows=(Array.isArray(folders)?folders:[]).filter(item=>item&&item.path).slice(0,12).map(item=>({id:String(item.id||''),name:String(item.name||item.id||''),path:String(item.path),primary:Boolean(item.primary)}));try { localStorage.setItem('beast.v2.workspace.folders',JSON.stringify(rows)); } catch (_) {} BeastStore.patch('workspace',{roots:rows});return rows; }
  async function executionTargetSessions() { const api=desktop(); if(!api?.executionTargetSessions) return {ok:true,sessions:[],active:BeastStore.get().workspace.executionTarget || {kind:'local'}}; return await api.executionTargetSessions(); }
  async function refreshWorkspaceFolders(){const api=desktop();if(!api?.workspaceFolders)return {root:workspaceRoot(),folders:BeastStore.get().workspace.roots||[]};const result=await api.workspaceFolders();if(result?.root)setRoot(result.root,{folders:result.folders||[]});return result||{root:workspaceRoot(),folders:BeastStore.get().workspace.roots||[]};}
  async function addWorkspaceFolder(){const api=desktop();if(!api?.addWorkspaceFolder)throw new Error('Adding workspace folders is available only in the BEAST desktop shell.');const result=await api.addWorkspaceFolder();if(result?.root)setRoot(result.root,{folders:result.folders||[]});return result;}
  async function removeWorkspaceFolder(id){const api=desktop();if(!api?.removeWorkspaceFolder)throw new Error('Removing workspace folders is available only in the BEAST desktop shell.');const result=await api.removeWorkspaceFolder(id);if(result?.ok&&result.root)setRoot(result.root,{folders:result.folders||[]});return result;}
  async function sha256(value) { if(!globalThis.crypto?.subtle)return '';const bytes=new TextEncoder().encode(String(value||''));const digest=await globalThis.crypto.subtle.digest('SHA-256',bytes);return [...new Uint8Array(digest)].map(byte=>byte.toString(16).padStart(2,'0')).join(''); }
  async function saveRemoteFile(reference, content, originalContent) {
    const remote=parseRemoteRef(reference);if(!remote)throw new Error('Active editor tab is not a remote file.');
    const api=desktop();if(!api?.writeRemoteFile)throw new Error('Remote file saves are available only in the BEAST desktop shell.');
    const expectedDigest=originalContent===undefined?'':await sha256(originalContent);const result=await api.writeRemoteFile({host:remote.host,path:remote.path,content:String(content || ''),expectedDigest});if(!result?.ok){const error=new Error(result?.error || 'Remote file save failed.');error.conflict=Boolean(result?.conflict);throw error;}return result;
  }
  function workspaceFolderForPath(reference){const value=String(reference||'');const match=value.match(/^@([^/]+)\/(.+)$/);const folders=BeastStore.get().workspace.roots||[];if(!match)return {root:workspaceRoot(),path:value,folder:folders.find(item=>item.primary)||folders[0]||null};const folder=folders.find(item=>item.id===match[1]);return {root:folder?.path||workspaceRoot(),path:match[2],folder:folder||null};}
  async function saveTargetFile(reference, content, originalContent) {
    const target=BeastStore.get().workspace.executionTarget || {kind:'local'}; const folder=workspaceFolderForPath(reference); const api=desktop();
    if (target.kind==='local') throw new Error('Local files remain SourcePlan-governed.');
    if (!api?.writeTargetFile) throw new Error('Target-aware file saves are available only in the BEAST desktop shell.');
    const expectedDigest=originalContent===undefined?'':`sha256:${await sha256(originalContent)}`;
    const result=await api.writeTargetFile({rootId:folder.folder?.id || '',path:folder.path,content:String(content ?? ''),expectedDigest,target});
    if (!result?.ok) { const error=new Error(result?.error || 'Target file save failed.'); error.conflict=Boolean(result?.conflict); throw error; }
    return result;
  }
  function gatewayUrl() { return BeastStore.get().connection.gatewayUrl || window.gatewayUrl || DEFAULT_GATEWAY; }
  function executionTarget() {
    return BeastStore.get().workspace.executionTarget
      || JSON.parse(localStorage.getItem('beast.v2.workspace.execution-target') || '{"kind":"local"}');
  }

  function setExecutionTarget(target = { kind: 'local' }) {
    const kind = ['local', 'ssh', 'container'].includes(target?.kind) ? target.kind : 'local';
    const selected = kind === 'ssh'
      ? { kind, host: String(target.host || '').trim(), path: String(target.remoteRoot || target.path || '~'), remoteRoot: String(target.remoteRoot || target.path || '~'), remotePython: String(target.remotePython || ''), transport: 'ssh' }
      : kind === 'container'
        ? { kind, containerId: String(target.containerId || target.id || target.name || '').trim(), name: String(target.name || target.containerId || target.id || '').trim(), workspaceFolder: String(target.workspaceFolder || target.path || '/workspace'), root: String(target.root || workspaceRoot()), transport: 'docker' }
        : { kind: 'local', label: 'Local workspace', root: workspaceRoot(), transport: 'local' };
    localStorage.setItem('beast.v2.workspace.execution-target', JSON.stringify(selected));
    BeastStore.patch('workspace', { executionTarget: selected });
    const api = desktop();
    if (api?.setExecutionTarget) {
      Promise.resolve(api.setExecutionTarget(selected)).then(result => {
        if (result?.ok === false) throw new Error(result.error || 'Execution target was rejected.');
      }).catch(error => {
        BeastStore.patch('compatibility', { runtime: { ...BeastStore.get().compatibility.runtime, remote: { ...BeastStore.get().compatibility.runtime.remote, targetError: String(error.message || error) } } });
      });
    }
    return selected;
  }

  async function listExecutionTargets(options = {}) {
    const api = desktop();
    if (!api?.listExecutionTargets) throw new Error('Execution target discovery is available only in the BEAST desktop shell.');
    const result = await api.listExecutionTargets({ ...options, root: workspaceRoot() });
    if (!result?.ok) throw new Error(result?.error || 'Execution target discovery failed.');
    if (result.active) {
      localStorage.setItem('beast.v2.workspace.execution-target', JSON.stringify(result.active));
      BeastStore.patch('workspace', { executionTarget: result.active });
    }
    return result;
  }

  function withTimeout(signal, timeoutMs = 5000) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort('timeout'), timeoutMs);
    const abort = () => controller.abort(signal.reason);
    if (signal?.aborted) abort();
    else signal?.addEventListener('abort', abort, { once: true });
    return { signal: controller.signal, done() { window.clearTimeout(timer); signal?.removeEventListener('abort', abort); } };
  }

  async function fetchJson(path, options = {}) {
    const target = new URL(path, gatewayUrl());
    const timer = withTimeout(options.signal, options.timeoutMs || 5000);
    try {
      const response = await fetch(target, {
        method: options.method || 'GET',
        headers: options.body ? { 'Content-Type': 'application/json' } : undefined,
        body: options.body ? JSON.stringify(options.body) : undefined,
        signal: timer.signal
      });
      if (!response.ok) throw new Error(`${response.status} ${response.statusText}`.trim());
      return await response.json();
    } finally { timer.done(); }
  }

  async function status(options = {}) {
    if (demoMode) {
      const result = { gatewayUrl: DEFAULT_GATEWAY, repoRoot: '/demo/BEAST', version: 'phase6-demo', health: { ok: true, local_mode: true } };
      BeastStore.patch('connection', { status: 'online', gatewayUrl: DEFAULT_GATEWAY, localMode: true, demoMode: true, build: 'BEAST Phase 6 Demo', checkedAt: Date.now(), error: '' });
      if (workspaceRoot() !== '/demo/BEAST') setRoot('/demo/BEAST');
      return result;
    }
    const api = desktop();
    try {
      const result = api?.status ? await api.status() : await fetchJson('/edgek/root-info', options);
      const gateway = result?.gatewayUrl || window.gatewayUrl || DEFAULT_GATEWAY;
      BeastStore.patch('connection', {
        status: result?.health?.ok === false ? 'offline' : 'online', gatewayUrl: gateway,
        localMode: Boolean(result?.health?.local_mode), build: result?.desktopVersion || result?.version || 'BEAST Phase 6',
        checkedAt: Date.now(), error: ''
      });
      if (!workspaceRoot()) {
        if (result?.repoRoot) setRoot(result.repoRoot);
        else if (!api?.status) {
          const info = await fetchJson('/edgek/ide/snapshot', options);
          if (!workspaceRoot() && info?.workspace_root) setRoot(info.workspace_root);
        }
      }
      window.gatewayUrl = gateway;
      return result;
    } catch (error) {
      BeastStore.patch('connection', { status: 'offline', checkedAt: Date.now(), error: String(error.message || error) });
      return null;
    }
  }

  function setRoot(root, options = {}) {
    // Normalize the native chooser result before it reaches stored workspace state.
    const candidate = typeof root === 'string' ? root
      : root && typeof root === 'object'
        ? (root.path || root.root || root.workspaceRoot || '') : '';
    if (typeof candidate !== 'string' || !candidate.trim() || candidate === '[object Object]') {
      throw new Error('Workspace chooser returned no valid root path.');
    }
    const value = candidate;
    localStorage.setItem('beast.v2.workspace.root', value);
    BeastStore.transaction(next => {
      next.workspace = { ...next.workspace, root: value, selectedPath: '', currentText: '', originalText: '', dirty: false, error: '', indexedAt: 0 };
      next.editor = { ...next.editor, openTabs: [], activePath: '', dirtyPaths: [], outline: [], owner: 'unmounted' };
      next.sourcePlan = { ...next.sourcePlan, status: 'idle', message: 'No editor draft yet.', plan: null, lifecycle: null, selectedOperationIds: [], previewText: '', originalText: '', proposedText: '', activeOperationId: '', stale: false, error: '', lastApply: null };
    });
    window.workspaceRoot = value;
    if (Array.isArray(options.folders)) setWorkspaceFolders(options.folders);
    else if (!Array.isArray(BeastStore.get().workspace.roots) || !BeastStore.get().workspace.roots.length) {
      setWorkspaceFolders([{ id:'active-workspace', name:value.replace(/[\/]+$/, '').split(/[\/]/).pop() || 'workspace', path:value, primary:true }]);
    }
    return value;
  }

  async function chooseWorkspace() {
    if (demoMode) return setRoot('/demo/BEAST');
    const api = desktop();
    if (!api?.chooseWorkspace) {
      const info = await fetchJson('/edgek/ide/snapshot');
      if (!info?.workspace_root) throw new Error('Gateway has no selected workspace.');
      return setRoot(info.workspace_root);
    }
    const selected = await api.chooseWorkspace();
    if (selected) {
      setRoot(selected);
      listeners.workspace.forEach(listener => listener(selected));
      BeastStore.addLedger(`Workspace selected: ${selected}`);
    }
    return selected;
  }

  function normalizeFiles(payload) {
    const rows = Array.isArray(payload) ? payload : payload?.files || payload?.items || payload?.entries || [];
    return rows.map(row => {
      if (typeof row === 'string') return { path: row, name: row.split('/').pop(), type: 'file', size: '' };
      const path = row.path || row.name || row.file || '';
      return { ...row, path, name: row.name || path.split('/').pop(), type: row.type || row.kind || (path.endsWith('/') ? 'directory' : 'file'), size: row.size ?? row.bytes ?? '' };
    }).filter(row => row.path);
  }

  async function listFiles(options = {}) {
    const root = workspaceRoot();
    if (!root) return [];
    BeastStore.patch('workspace', { loading: true, error: '' });
    try {
      let files;
      if (demoMode) files = Object.entries(DEMO_FILES).map(([path, text]) => ({ path, name: path.split('/').pop(), type: 'file', size: text.length }));
      else {
        const api = desktop();
        let payload;
        const target=BeastStore.get().workspace.executionTarget || {kind:'local'};
        // Local worktrees must be listed by their absolute active root. Using the
        // previous workspace-folder ID here makes a freshly created worktree look
        // empty even though Git checked out every tracked file correctly.
        if (target.kind === 'local' && api?.listFiles) payload = await api.listFiles(root, options.limit || 2000);
        else if (api?.listTargetFiles) payload = await api.listTargetFiles({rootId:workspaceFolderForPath('').folder?.id || '',rootPath:root,limit:options.limit || 2000,target});
        else if (api?.listFiles) payload = await api.listFiles(root, options.limit || 2000);
        else payload = await fetchJson(`/edgek/workspace/files?${new URLSearchParams({ root_path: root, limit: String(options.limit || 1000) })}`, options);
        files = normalizeFiles(payload);
      }
      BeastStore.patch('workspace', { files, loading: false, error: '', indexedAt: Date.now() });
      BeastStore.addLedger(`Workspace indexed: ${files.length} entries`);
      return files;
    } catch (error) {
      BeastStore.patch('workspace', { loading: false, error: String(error.message || error) });
      return [];
    }
  }

  async function loadFile(path, options = {}) {
    const root = workspaceRoot();
    const remote=parseRemoteRef(path);
    if ((!root && !remote) || !path) return null;
    if (demoMode) return { path, text: DEMO_FILES[path] ?? '', payload: { content: DEMO_FILES[path] ?? '', demo: true } };
    const api = desktop();
    let payload;
    if (remote) {
      if (!api?.readRemoteFile) throw new Error('Remote file access is available only in the BEAST desktop shell.');
      payload=await api.readRemoteFile({host:remote.host,path:remote.path});
    } else if (api?.readTargetFile && ((BeastStore.get().workspace.executionTarget || {kind:'local'}).kind !== 'local' || /^@[^/]+\//.test(String(path)))) payload = await api.readTargetFile({rootId:workspaceFolderForPath(path).folder?.id || '',path:workspaceFolderForPath(path).path,maxChars:options.maxChars || 1000000,target:BeastStore.get().workspace.executionTarget || {kind:'local'}});
    else if (api?.readFile) payload = await api.readFile(root, path, options.maxChars || 1000000);
    else payload = await fetchJson(`/edgek/workspace/file?${new URLSearchParams({ root_path: root, path, max_chars: String(options.maxChars || 1000000) })}`, options);
    if (payload?.ok === false) throw new Error(payload.error || (remote ? 'Unable to read remote file.' : 'The gateway could not read this file.'));
    const text = typeof payload === 'string' ? payload : payload?.content ?? payload?.text ?? '';
    return { path, text, payload, remote };
  }

  async function readFile(path, options = {}) {
    try {
      const loaded = await loadFile(path, options);
      if (!loaded) return null;
      BeastStore.patch('workspace', { selectedPath: path, currentText: loaded.text, originalText: loaded.text, dirty: false, language: inferLanguage(path), error: '' });
      BeastStore.addLedger(`Opened ${path}`);
      return loaded;
    } catch (error) {
      BeastStore.patch('workspace', { error: String(error.message || error) });
      return null;
    }
  }

  function inferLanguage(path) {
    const ext = String(path || '').split('.').pop().toLowerCase();
    return ({ js:'javascript', jsx:'javascript', ts:'typescript', tsx:'typescript', py:'python', json:'json', md:'markdown', html:'html', css:'css', yml:'yaml', yaml:'yaml', sh:'shell', rs:'rust', go:'go', java:'java', c:'c', cpp:'cpp' })[ext] || 'plaintext';
  }

  function normalizeMission(snapshot = {}, route = {}) {
    const current = BeastStore.get().mission;
    const receipts = snapshot.evidence_bus?.receipts || snapshot.evidence_bus?.items || [];
    const agents = snapshot.agent_sessions?.sessions || (Array.isArray(snapshot.agent_sessions) ? snapshot.agent_sessions : []);
    const graphNodes = snapshot.code_cortex?.nodes || snapshot.code_cortex?.files || [];
    const steps = route.steps || route.route || route.faces || [];
    const pages = { Mission: 'mission', Models: 'models', Agents: 'agents', Tools: 'source', Review: 'review', Evidence: 'evidence', Crystalization: 'crystallization' };
    const path = steps.map(step => ({
      id: pages[step.face] || '',
      title: step.face || step.title || step.name || 'Unreported',
      status: step.status || 'Unreported'
    }));
    const health = snapshot.mission_cockpit?.health || snapshot.policy?.reintegration_health || {};
    return {
      id: snapshot.mission_cockpit?.mission_id || snapshot.mission_id || current.id,
      title: snapshot.objective || current.title,
      status: snapshot.status || current.status,
      progress: Number(snapshot.progress ?? snapshot.mission_cockpit?.progress ?? current.progress),
      health: Number(health.score ?? health.overall ?? health.health ?? current.health),
      confidence: health.confidence || current.confidence, risk: health.risk || current.risk,
      metrics: {
        artifacts: Number(snapshot.evidence_bus?.total ?? receipts.length ?? current.metrics.artifacts),
        checks: Number(snapshot.policy?.architecture_decisions?.decision_count ?? current.metrics.checks),
        traces: Number(snapshot.mission_lattice?.nodes ?? graphNodes.length ?? current.metrics.traces),
        evidenceItems: Number(snapshot.workspace_files?.files ?? receipts.length ?? current.metrics.evidenceItems),
        agents: Number(agents.length || current.metrics.agents)
      }, path, timeline: current.timeline
    };
  }

  async function snapshot(options = {}) {
    if (demoMode) {
      BeastStore.patch('mission', { progress: 58, health: 96, status: 'In Progress', lastRefreshAt: Date.now(), loading: false, error: '', metrics: { artifacts: 18, checks: 31, traces: 1842, evidenceItems: 96, agents: 7 } });
      return { demo: true };
    }
    const root = workspaceRoot();
    BeastStore.patch('mission', { loading: true, error: '' });
    try {
      const params = new URLSearchParams();
      if (root) params.set('root_path', root);
      const selected = BeastStore.get().workspace.selectedPath;
      if (selected) params.set('active_file', selected);
      params.set('objective', selected ? `Work on ${selected}` : 'BEAST desktop mission');
      const snap = await fetchJson(`/edgek/ide/snapshot?${params}`, options);
      let route = {};
      try { route = await fetchJson(`/edgek/ide/mission-route?${params}`, { ...options, timeoutMs: 3000 }); } catch (_) {}
      const normalized = normalizeMission(snap, route || {});
      BeastStore.transaction(next => { next.mission = { ...next.mission, ...normalized, loading: false, error: '', lastRefreshAt: Date.now() }; });
      BeastStore.addLedger('Mission snapshot refreshed');
      return snap;
    } catch (error) {
      BeastStore.patch('mission', { loading: false, error: String(error.message || error) });
      return null;
    }
  }

  async function actionsManifest(options = {}) {
    if (demoMode) return [];
    try {
      const payload = await fetchJson('/edgek/ide/actions/manifest', options);
      const actions = payload?.actions || payload?.items || (Array.isArray(payload) ? payload : []);
      BeastStore.set('actions', actions);
      return actions;
    } catch (_) { return []; }
  }

  function operationCommand(operation) {
    const q = value => `"${String(value || '').replace(/(["\\$`])/g, '\\$1')}"`;
    if (operation.op === 'create_file') return `touch ${q(operation.path)}`;
    if (operation.op === 'create_folder') return `mkdir -p ${q(operation.path)}`;
    if (operation.op === 'rename') return `mv ${q(operation.path)} ${q(operation.target)}`;
    if (operation.op === 'delete_file') return `rm ${q(operation.path)}`;
    return `workspace-file-op ${q(operation.path)}`;
  }

  async function classifyFileOperation(operation, options = {}) {
    if (demoMode || BeastStore.get().connection.status !== 'online') return { decision: 'warn', risk_level: 'local', reasons: [{ detail: 'Gateway unavailable or demo mode; operator confirmation required.' }] };
    return await fetchJson('/edgek/safety-governor/classify-command', { ...options, method: 'POST', body: { root_path: workspaceRoot(), command: operationCommand(operation), mode: 'operator', task_id: '', operator_override: 'BEAST Phase 2 file mutation requires explicit operator confirmation.' } });
  }

  async function fileOperation(operation, options = {}) {
    const api = desktop();
    if (demoMode) return { ok: false, error: 'Demo workspace is read-only.' };
    if (!api?.fileOperation) throw new Error('Desktop fileOperation API is unavailable.');
    return await api.fileOperation(workspaceRoot(), operation, options);
  }

  async function draftSourcePlan({ path, originalText, newText, selectedHunks = [] }, options = {}) {
    if (!path) throw new Error('Select a file before drafting SourcePlan.');
    if (demoMode || BeastStore.get().connection.status !== 'online') {
      const opId = `op-${Date.now().toString(36)}`;
      return {
        ok: true, local: true,
        plan: { plan_id: `LOCAL-${Date.now().toString(36).toUpperCase()}`, status: 'draft_requires_gateway', path, operations: [{ operation_id: opId, op: 'replace_file', path, selected: true, risk: 'medium', summary: 'Replace active editor buffer through governed apply.' }], selected_operations: [opId] },
        preview_text: localDiff(originalText, newText),
        preview: { operations: [{ operation_id: opId, diff_lines: localDiff(originalText, newText).split('\n') }] }
      };
    }
    return await fetchJson('/edgek/ide/sourceplan/from-editor', { ...options, method: 'POST', body: { root_path: workspaceRoot(), path, original_text: originalText, new_text: newText, objective: `Apply governed BEAST editor changes to ${path}`, provider: localStorage.getItem('beast.provider') || 'nvidia_nim', model: localStorage.getItem('beast.model') || 'meta/llama-3.1-8b-instruct', selected_hunks: selectedHunks } });
  }

  async function sourcePlanLifecycle(plan, options = {}) {
    if (!plan) return null;
    if (demoMode || BeastStore.get().connection.status !== 'online') {
      const ops = plan.operations || [];
      return { plan_id: plan.plan_id, status: 'draft_requires_gateway', can_verify: false, can_apply: false, score: 72, risk: 'medium', stale_operations: [], operations: ops, checks: [{ label: 'Editor diff compiled', status: 'pass' }, { label: 'Gateway verification', status: 'pending' }, { label: 'Rollback receipt', status: 'pending' }], action_contract: { requires_approval: true, evidence_closure: true, rollback_required: true } };
    }
    return await fetchJson('/edgek/ide/sourceplan/lifecycle', { ...options, method: 'POST', body: { root_path: workspaceRoot(), plan } });
  }

  async function verifySourcePlan(plan, options = {}) {
    if (!plan) throw new Error('No SourcePlan draft to verify.');
    if (demoMode || BeastStore.get().connection.status !== 'online') throw new Error('Verification requires the BEAST gateway.');
    return await fetchJson('/edgek/sourceplan/verify', { ...options, method: 'POST', body: { root_path: workspaceRoot(), plan } });
  }

  async function applySourcePlan(plan, options = {}) {
    if (!plan) throw new Error('No SourcePlan draft to apply.');
    if (demoMode || BeastStore.get().connection.status !== 'online') throw new Error('Apply requires the BEAST gateway.');
    return await fetchJson('/edgek/sourceplan/apply', { ...options, method: 'POST', body: { root_path: workspaceRoot(), plan, approved: true } });
  }

  async function rollbackLatestSourcePlan(options = {}) {
    if (demoMode || BeastStore.get().connection.status !== 'online') throw new Error('Rollback requires the BEAST gateway.');
    return await fetchJson('/edgek/sourceplan/rollback-latest', { ...options, method: 'POST', body: { root_path: workspaceRoot() } });
  }

  function localDiff(originalText = '', newText = '') {
    const before = String(originalText).split('\n');
    const after = String(newText).split('\n');
    const out = ['--- original', '+++ proposed'];
    const max = Math.max(before.length, after.length);
    for (let i = 0; i < max; i += 1) {
      if (before[i] === after[i]) { if (before[i] !== undefined) out.push(`  ${before[i]}`); continue; }
      if (before[i] !== undefined) out.push(`- ${before[i]}`);
      if (after[i] !== undefined) out.push(`+ ${after[i]}`);
    }
    return out.join('\n');
  }

  function bindDesktopEvents() {
    const api = desktop();
    api?.onWorkspaceSelected?.(payload => {
      const root=typeof payload==='string'?payload:payload?.root;
      if (!root) return;
      if (String(root) === workspaceRoot()) { if(Array.isArray(payload?.folders))setWorkspaceFolders(payload.folders); return; }
      setRoot(root,{folders:payload?.folders||[]}); listeners.workspace.forEach(listener => listener(root));
    });
    api?.onRefresh?.(() => listeners.refresh.forEach(listener => listener()));
    api?.onGatewayLog?.(lines => listeners.log.forEach(listener => listener(lines)));
  }

  function on(type, listener) { listeners[type]?.add(listener); return () => listeners[type]?.delete(listener); }

  window.BeastDesktopBridge = {
    status, chooseWorkspace, setRoot, listFiles, loadFile, readFile, snapshot, actionsManifest,
    inferLanguage, listTargetFiles: (...args) => desktop()?.listTargetFiles?.(...args), readTargetFile: (...args) => desktop()?.readTargetFile?.(...args), setWorkspaceFolders, refreshWorkspaceFolders, addWorkspaceFolder, removeWorkspaceFolder, workspaceFolderForPath, remoteRef, parseRemoteRef, saveRemoteFile, saveTargetFile, executionTargetSessions, classifyFileOperation, fileOperation, draftSourcePlan, sourcePlanLifecycle,
    verifySourcePlan, applySourcePlan, rollbackLatestSourcePlan, localDiff, bindDesktopEvents, on, fetchJson,
    executionTarget, setExecutionTarget, listExecutionTargets,
    get workspaceRoot() { return workspaceRoot(); }, get gatewayUrl() { return gatewayUrl(); }, get demoMode() { return demoMode; }
  };
})();
