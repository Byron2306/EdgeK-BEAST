(() => {
  const MUTATION_SELECTORS = [
    '[data-ai-action="worktree-agent"]','[data-ai-action="sourceplan"]',
    '[data-terminal-action="execute"]','[data-terminal-action="chat-start"]',
    '[data-notebook-action="run-cell"]','[data-notebook-action="run-all"]',
    '[data-runtime-action^="notebook-"]','[data-runtime-action^="extension-"]',
    '[data-compat-install-kind]','[data-mission-action="start"]'
  ].join(',');

  let snapshot = { mode: 'restricted', restricted: true, restrictions: [] };
  let disposer = null;

  const endpoint = '/edgek/ide/workspace-trust';
  function authority() {
    if (window.beastDesktop) return window.beastDesktop;
    if (!['127.0.0.1','localhost','[::1]'].includes(location.hostname) ||
        new URLSearchParams(location.search).get('demo') === '1' ||
        (BeastRuntime.gatewayUrl && BeastRuntime.gatewayUrl !== location.origin)) return null;
    return {
      workspaceTrust:() => BeastRuntime.request(endpoint, {cacheTtl:0, attempts:1}),
      setWorkspaceTrust:payload => BeastRuntime.request(endpoint, {method:'POST', body:payload,
        headers:{'X-Beast-Workspace-Decision':'explicit'}})
    };
  }
  function isRestricted() {
    return snapshot.restricted || snapshot.workspaceRoot !== BeastStore.get().workspace.root;
  }
  async function decide(mode, confirmDecision) {
    const workspaceRoot = BeastStore.get().workspace.root;
    const api = authority();
    if (!workspaceRoot || !api?.setWorkspaceTrust) throw new Error('Workspace trust host unavailable.');
    const prompt = mode === 'trusted' ? 'Trust this workspace for executable IDE actions?' : 'Restrict this workspace?';
    const message = prompt + '\n\n' + workspaceRoot;
    const confirmed = typeof confirmDecision === 'function' ? await confirmDecision(message) : window.confirm(message);
    if (!confirmed) return false;
    if (workspaceRoot !== BeastStore.get().workspace.root) throw new Error('Workspace changed during confirmation.');
    const value = await api.setWorkspaceTrust({workspaceRoot, mode, reason:'Explicit operator decision in the IDE.'});
    if (workspaceRoot !== BeastStore.get().workspace.root || value?.workspaceRoot !== workspaceRoot || value.mode !== mode) {
      throw new Error('Trust host did not confirm the selected workspace.');
    }
    apply(value);
    return true;
  }

  function ensureBanner() {
    let banner = document.getElementById('beastWorkspaceTrustBar');
    if (banner) return banner;
    banner = document.createElement('section');
    banner.id = 'beastWorkspaceTrustBar';
    banner.className = 'beast-workspace-trust-bar restricted';
    banner.setAttribute('role', 'status');
    banner.setAttribute('aria-live', 'polite');
    banner.innerHTML = `<span class="trust-mark">◆</span><div><b data-workspace-trust-label>RESTRICTED MODE</b><small data-workspace-trust-detail>Executable workspace features are disabled until explicitly trusted.</small></div><button type="button" data-workspace-trust-action="toggle">Trust Workspace</button>`;
    const rail = document.getElementById('beastContextRail') || document.body;
    rail.appendChild(banner);
    banner.addEventListener('click', async event => {
      const action = event.target.closest('[data-workspace-trust-action]')?.dataset.workspaceTrustAction;
      if (action !== 'toggle') return;
      try {
        await decide(isRestricted() ? 'trusted' : 'restricted');
      } catch (error) {
        banner.querySelector('[data-workspace-trust-detail]').textContent = String(error.message || error);
      }
    });
    return banner;
  }

  function patchStore(value) {
    try {
      const trust = BeastStore.get().trust || {};
      BeastStore.patch('trust', { ...trust, workspaceTrust: value, boundary: { ...(trust.boundary || {}), mode: value.restricted ? 'Restricted' : 'Trusted' } });
    } catch (_) {}
  }

  function gateDom() {
    document.documentElement.dataset.workspaceTrust = isRestricted() ? 'restricted' : 'trusted';
    document.querySelectorAll(MUTATION_SELECTORS).forEach(button => {
      if (isRestricted()) {
        button.dataset.trustDisabled = 'true';
        button.disabled = true;
        button.title = 'Disabled by BEAST Workspace Trust restricted mode.';
      } else if (button.dataset.trustDisabled === 'true') {
        delete button.dataset.trustDisabled;
        button.disabled = false;
        if (button.title === 'Disabled by BEAST Workspace Trust restricted mode.') button.removeAttribute('title');
      }
    });
  }

  function apply(value = {}) {
    snapshot = { ...snapshot, ...value, restricted: value.mode !== 'trusted' };
    const banner = ensureBanner();
    banner.classList.toggle('restricted', snapshot.restricted);
    banner.classList.toggle('trusted', !snapshot.restricted);
    banner.querySelector('[data-workspace-trust-label]').textContent = snapshot.restricted ? 'RESTRICTED MODE' : 'WORKSPACE TRUSTED';
    banner.querySelector('[data-workspace-trust-detail]').textContent = snapshot.restricted
      ? 'Agents, terminals, tasks, debugging, notebooks, executable extensions, workspace settings, hooks, and source mutation are disabled.'
      : 'Executable workspace features are enabled and remain governed by normal BEAST policy.';
    banner.querySelector('[data-workspace-trust-action]').textContent = snapshot.restricted ? 'Trust Workspace' : 'Restrict Workspace';
    patchStore(snapshot);
    gateDom();
    window.dispatchEvent(new CustomEvent('beast-workspace-trust-changed', { detail: snapshot }));
  }

  async function refresh() {
    try {
      const value = await authority()?.workspaceTrust?.({workspaceRoot:BeastStore.get().workspace.root});
      if (value) apply(value);
    } catch (_) { apply({mode:'restricted',workspaceRoot:''}); }
  }

  const observer = new MutationObserver(() => gateDom());
  function start() {
    ensureBanner();
    observer.observe(document.body, { childList: true, subtree: true });
    refresh();
    disposer = window.beastDesktop?.onWorkspaceTrustChanged?.(apply) || null;
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true }); else start();

  window.BeastWorkspaceTrust = Object.freeze({ refresh, apply, decide, authority, get: () => ({ ...snapshot }), isRestricted });
  window.addEventListener('beforeunload', () => { observer.disconnect(); if (typeof disposer === 'function') disposer(); }, { once: true });
})();
