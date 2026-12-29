(() => {
  let revision = 0;
  let nextFrame = null;
  let controller = null;
  let disposeActive = null;

  async function request(page, renderer, options = {}) {
    const myRevision = ++revision;
    controller?.abort('superseded');
    controller = new AbortController();
    // Superseded requests still settle. Only the latest revision mounts a page.
    if (!nextFrame) {
      nextFrame = new Promise(resolve => requestAnimationFrame(() => {
        nextFrame = null;
        resolve();
      }));
    }
    await nextFrame;
    if (myRevision !== revision) return false;

    const outlet = document.getElementById('beastPageOutlet');
    if (!outlet) throw new Error('Missing #beastPageOutlet');
    outlet.setAttribute('aria-busy', 'true');

    try {
      const result = await renderer({ page, signal: controller.signal, revision: myRevision, options });
      if (myRevision !== revision || controller.signal.aborted) {
        result?.dispose?.();
        return false;
      }

      disposeActive?.();
      disposeActive = null;

      if (typeof result === 'string') outlet.innerHTML = result;
      else if (result instanceof Node) outlet.replaceChildren(result);
      else if (result?.node instanceof Node) {
        outlet.replaceChildren(result.node);
        disposeActive = typeof result.dispose === 'function' ? result.dispose : null;
      } else {
        outlet.replaceChildren();
      }

      const root = outlet.firstElementChild;
      if (root && window.BeastPageWorkloads) {
        const disposePage = disposeActive;
        const disposeWorkloads = BeastPageWorkloads.mount(root, page, controller.signal);
        disposeActive = () => { disposeWorkloads(); disposePage?.(); };
      }
      outlet.dataset.renderRevision = String(myRevision);
      outlet.dataset.renderPage = page;
      return true;
    } finally {
      if (myRevision === revision) outlet.removeAttribute('aria-busy');
    }
  }

  function cancel() {
    revision += 1;
    controller?.abort('cancelled');
    disposeActive?.();
    disposeActive = null;
  }

  window.BeastRenderScheduler = { request, cancel, get revision() { return revision; } };
})();
