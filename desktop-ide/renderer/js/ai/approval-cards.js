// BEAST Pair Programmer renderer module: approval-cards.js
(() => {
  const registry = window.BeastAICodingModules = window.BeastAICodingModules || {};
  registry.createApprovalCards = runtime => {
  const api = runtime.api;

  function renderSafeValue(value) {
    if (value == null) return '';
    if (typeof value === 'string') return value;
    try { return JSON.stringify(value, null, 2); } catch { return String(value); }
  }

  let activeDialog = null;

  function requestOperatorDecision({ payload, capabilities, runId, scope, isCurrent, save }) {
    return new Promise(resolve => {
      if (activeDialog) activeDialog.close(null);
      const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
      const card = payload;
      const safeArgs = payload.safe_arguments || capabilities;
      const destination = payload.execution_target_payload || {};
      const kind = payload.execution_target;
      const destinationKnown = kind === 'local' ||
        (kind === 'ssh' && Boolean(destination.host && destination.remoteRoot)) ||
        (kind === 'container' && Boolean(destination.containerId && destination.workspaceFolder));
      const destinationLabel = kind === 'ssh'
        ? `SSH ${destination.host || 'UNKNOWN'}:${destination.remoteRoot || 'UNKNOWN'}`
        : kind === 'container'
          ? `Container ${destination.containerId || 'UNKNOWN'}:${destination.workspaceFolder || 'UNKNOWN'}`
          : kind === 'local' ? `Local workspace · ${scope}` : 'Unverified destination';
      const files = card.affected_files || payload.paths || capabilities.flatMap(item => item.paths || []);
      const dialog = document.createElement('dialog');
      dialog.className = 'phase5-approval-dialog';
      dialog.dataset.beastApprovalDialog = 'true';
      dialog.setAttribute('role','alertdialog');
      dialog.setAttribute('aria-label','Governed tool approval');
      dialog.innerHTML = `<form>
        <header><div><b>${esc(card.summary || 'Governed tool approval')}</b><small>${esc(card.tool_id || capabilities.map(item => item.label || item.id).join(', ') || 'capability request')}</small></div><span class="beast-pill">${esc(card.risk_class || 'UNCLASSIFIED')}</span></header>
        <section class="phase5-approval-grid">
          <div><span>Run / step</span><b>${esc(card.run_id || runId || 'current')} · ${esc(card.step_id || 'unspecified')}</b></div>
          <div><span>Permission mode</span><b>${esc(card.permission_mode || BeastStore.get().aiCoding.mode || 'guided')}</b></div>
          <div><span>Target</span><b>${esc(destinationLabel)}</b></div>
          <div><span>Expiry</span><b>${esc(card.approval?.expires_at || card.expires_at || 'one use')}</b></div>
        </section>
        <details open><summary>Safe arguments</summary><pre>${esc(renderSafeValue(safeArgs) || 'No safe argument view supplied.')}</pre></details>
        <details><summary>Affected resources</summary><pre>${esc((files || []).join('\n') || card.command || card.url || 'No affected resources declared.')}</pre></details>
        <p>${esc((card.expected_side_effects || []).join(' · ') || 'Source writes remain behind the SourcePlan promotion boundary.')}</p>
        <p role="status" data-approval-status></p><footer><button type="button" data-approval-action="reject">Reject</button><button type="button" data-approval-action="later">Decide later</button><button type="submit" ${destinationKnown ? '' : 'disabled title="Destination identity is missing"'}>Approve once</button></footer>
      </form>`;
      document.body.append(dialog);
      const close = decision => {
        unsubscribe();
        dialog.close();
        dialog.remove();
        activeDialog = null;
        resolve(decision);
      };
      const unsubscribe = BeastStore.subscribe(() => {
        if (!isCurrent()) close(null);
      }, {immediate:false});
      activeDialog = {runId, id:payload.request_id, scope, close, isCurrent};
      dialog.showModal();
      let saving = false;
      const decide = async approved => {
        if (saving) return;
        if (!isCurrent()) { close(null); return; }
        if (approved && !destinationKnown) return;
        saving = true;
        const buttons = [...dialog.querySelectorAll('button')];
        buttons.forEach(button => { button.disabled = true; });
        try {
          await save(approved);
          if (dialog.isConnected) close(approved);
        } catch (error) {
          if (!dialog.isConnected) return;
          dialog.querySelector('[data-approval-status]').textContent = String(error.message || error);
          buttons.forEach(button => { button.disabled = false; });
          dialog.querySelector('[type="submit"]').disabled = !destinationKnown;
        } finally { saving = false; }
      };
      dialog.querySelector('[data-approval-action="reject"]').addEventListener('click', () => decide(false));
      dialog.querySelector('[data-approval-action="later"]').addEventListener('click', () => close(null));
      dialog.addEventListener('cancel', event => { event.preventDefault(); if (!saving) close(null); });
      dialog.querySelector('form').addEventListener('submit', event => { event.preventDefault(); decide(true); });
    });
  }

  async function reviewPendingApproval({payload = null, run = null, assistantId, eventSource} = {}) {
    eventSource ??= runtime.streamState.stream;
    const runId = runtime.streamState.runId;
    const scope = runtime.root();
    const gateway = runtime.gatewayUrl();
    const isCurrent = () => runtime.gatewayUrl() === gateway && runtime.streamState.stream === eventSource &&
      runtime.streamState.runId === runId && runtime.root() === scope;
    if (!eventSource || (payload?.run_id && payload.run_id !== runId)) return;
    if (activeDialog && !activeDialog.isCurrent()) activeDialog.close(null);
    if (activeDialog && activeDialog.runId === runId && activeDialog.scope === scope &&
        (!payload || activeDialog.id === payload.request_id)) return;
    const path = '/edgek/agent-runs/' + encodeURIComponent(runId);
    const query = '?root_path=' + encodeURIComponent(scope);
    try {
      if (runId) {
        const list = await BeastRuntime.request(path + '/approvals' + query, {cacheTtl:0});
        const row = list.approvals?.find(item => item.run_id === runId && item.status === 'pending' &&
          (payload ? item.approval_id === payload.request_id : Array.isArray(item.request?.capabilities)));
        if (!isCurrent() || !row) return;
        payload = {...payload, ...row.request, request_id:row.approval_id, run_id:runId};
        if (!payload.execution_target) {
          run ??= (await BeastRuntime.request(path + query, {cacheTtl:0})).run;
          if (!isCurrent() || run?.run_id !== runId) return;
          payload.execution_target = run.request?.execution_target;
          payload.execution_target_payload = run.request?.execution_target_payload;
        }
      }
      if (!payload || !isCurrent() || (activeDialog?.id === payload.request_id && activeDialog.runId === runId && activeDialog.scope === scope)) return;
      const capabilities = Array.isArray(payload.capabilities) ? payload.capabilities : [];
      api.holdApprovalWatchdog();
      api.patch({status:'waiting-for-approval', error:''});
      const approved = await requestOperatorDecision({payload, capabilities, runId, scope, isCurrent,
        save:async approved => {
          const body = {root_path:scope, approved, scope:'once', capabilities:capabilities.map(item => item.id),
            paths:capabilities.flatMap(item => item.paths || [])};
          if (!runId && !approved) return;
          const url = runId ? path + '/approvals/' + encodeURIComponent(payload.request_id) : '/edgek/ide/agent-sessions/capabilities/grant';
          const result = await BeastRuntime.request(url, {method:'POST', timeoutMs:10000,
            body:{...body, session_id:payload.session_id, request_id:payload.request_id}});
          if (result?.ok !== true) throw new Error(result?.error || 'The gateway did not confirm this decision.');
        }});
      if (approved === null || !isCurrent()) return;
      api.resumeApprovalWatchdog();
      if (BeastStore.get().aiCoding.status === 'waiting-for-approval') api.patch({status:'streaming',error:''});
      api.appendTrace('permission', approved ? 'Capability approval recorded for this run.' : 'Capability request declined.');
      if (assistantId) api.appendTurn(assistantId, {type:'permission_request', kind:'permission',
        text:approved ? 'Approved requested capabilities' : 'Declined requested capabilities', state:'done'});
    } catch (error) {
      if (isCurrent()) api.patch({status:'waiting-for-approval',error:String(error.message || error)});
    }
  }

  function handlePermissionRequest({event, assistantId, eventSource}) {
    if (runtime.streamState.stream !== eventSource) return;
    api.armWatchdog(assistantId, eventSource);
    return reviewPendingApproval({payload:api.eventPayload(event), assistantId, eventSource});
  }
    return { handlePermissionRequest, reviewPendingApproval };
  };
})();
