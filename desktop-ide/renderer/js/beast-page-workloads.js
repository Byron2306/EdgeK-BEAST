(() => {
  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function field(parent, name, input) {
    const label = element('label', name + ' ');
    label.append(input);
    parent.append(label);
    return input;
  }

  function password(form, name) {
    const input = element('input');
    input.type = 'password';
    input.autocomplete = 'off';
    return field(form, name, input);
  }

  function editValue(parent, name, initial) {
    const kind = typeof initial;
    const input = element(kind === 'object' ? 'textarea' : 'input');
    if (kind === 'boolean') {
      input.type = 'checkbox';
      input.checked = initial;
    } else {
      if (kind === 'number') { input.type = 'number'; input.step = '1'; }
      input.required = true;
      input.value = kind === 'object' ? JSON.stringify(initial) : String(initial);
    }
    field(parent, name, input);
    return () => kind === 'boolean' ? input.checked :
      kind === 'number' ? input.valueAsNumber : kind === 'object' ? JSON.parse(input.value) : input.value;
  }

  function canonical(value) {
    if (Array.isArray(value)) return value.map(canonical);
    if (value && typeof value === 'object') {
      return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
    }
    return value;
  }

  function showEvidence(out, rows) {
    for (const row of rows) {
      const card = element('details');
      const metric = row.runtime_measurement;
      const count = metric ? metric.successful_verified_requests + ' ' + row.measurement_unit : 'no request count reported';
      card.append(element('summary', row.name + ' · ' + count));
      const detail = {
        id:row.id, configuration:row.configured ?? 'unreported', measurement:metric,
        review_events:row.current_review_events, historical_qualification:row.historical_level,
        qualification_in_evidence_register:row.candidate_level, source:row.current_sources,
        contribution:row.contribution, limitations:row.limitations, historical_receipt:row.receipt,
        historical_receipt_sha256:row.review_evidence_sha256
      };
      card.append(element('pre', JSON.stringify(detail,null,2)));
      out.append(card);
    }
  }

  function mount(root, page, routeSignal) {
    const spec = window.BeastPageOperations[page];
    if (!spec) return () => {};
    const [title, ...operations] = spec;
    operations.push({label:'Read faculty evidence for this page', path:'/edgek/crystal-compute/ide-surfaces/' + page, method:'GET', reader:true, evidence:true});
    const section = element('section', undefined, 'beast-card wide beast-page-workloads');
    section.dataset.workloads = page;
    const form = element('form');
    const select = field(form, 'Operation', element('select'));
    for (const op of operations) select.add(new Option(op.label));
    const fields = element('div');
    const keys = element('div');
    const reader = password(keys,'Evidence reader token');
    const labKey = password(keys,'Laboratory key');
    const submit = element('button', undefined, 'beast-button');
    submit.type = 'submit';
    const status = element('p');
    status.setAttribute('role','status');
    const output = element('div');
    form.append(fields, keys, submit);
    section.append(element('h3',title));
    const disposeReadings = BeastSurfaceReadings.mount(section,page,routeSignal);
    section.append(form,status,output);
    const header = root.querySelector('.beast-page-head');
    if (page === 'models') {
      const details = document.createElement('details');
      const title = document.createElement('summary');
      title.textContent = 'Laboratory workloads and evidence';
      details.append(title, section);
      root.append(details);
    } else if (header) header.after(section); else root.append(section);
    let readers = {}, parameter, controller, revision = 0;
    const gateway = () => new URL(BeastRuntime.gatewayUrl).origin;
    let boundOrigin = gateway();

    function setup() {
      revision++;
      controller?.abort();
      const op = operations[select.selectedIndex];
      fields.replaceChildren();
      readers = Object.fromEntries(Object.entries(op.body || {}).map(([key,val]) => [key,editValue(fields,key,val)]));
      const match = op.path.match(/\{(\w+)\}/);
      parameter = match && editValue(fields,match[1] + ' identity','');
      if (op.path.endsWith('/dimensional-evaluation')) {
        const mode = fields.querySelector('label:last-child input');
        mode.readOnly = true;
      }
      reader.parentElement.hidden = !op.reader;
      labKey.parentElement.hidden = !op.lab;
      reader.required = !!op.reader;
      labKey.required = !!op.lab;
      submit.disabled = false;
      submit.textContent = op.label;
      output.replaceChildren();
      status.textContent = '';
    }
    function clearKeys() { reader.value = ''; labKey.value = ''; }
    function cancel() { revision++; controller?.abort(); clearKeys(); }
    async function execute(event) {
      event.preventDefault();
      if (submit.disabled) return;
      const op = operations[select.selectedIndex];
      const turn = ++revision;
      controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 35000);
      submit.disabled = true;
      output.replaceChildren();
      try {
        if (window.BeastDesktopBridge?.demoMode) throw Error('Choose a live gateway to run this operation.');
        if (gateway() !== boundOrigin) {
          clearKeys(); boundOrigin = gateway();
          throw Error('Gateway changed. Review the destination and enter its credentials again: ' + boundOrigin);
        }
        const host = new URL(boundOrigin);
        if (host.protocol !== 'https:' && !(host.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(host.hostname))) {
          throw Error('Select an HTTPS or loopback gateway.');
        }
        const headers = {Accept:'application/json'};
        if (op.reader) headers.Authorization = 'Bearer ' + reader.value;
        if (op.lab) headers['X-Beast-Lab-Key'] = labKey.value;
        const path = parameter ? op.path.replace(/\{\w+\}/, encodeURIComponent(parameter())) : op.path;
        const options = {method:op.method, headers, credentials:'omit', redirect:'error', cache:'no-store', signal:controller.signal};
        if (op.body) {
          const body = Object.fromEntries(Object.entries(readers).map(([key,get]) => [key,get()]));
          if (op.path.endsWith('/dimensional-evaluation')) body.mode = 'evaluate';
          options.body = JSON.stringify(body);
          headers['Content-Type'] = 'application/json';
        }
        status.textContent = op.method + ' ' + path;
        const response = await fetch(new URL(path,boundOrigin),options);
        const data = await response.json();
        if (turn !== revision) return;
        const packet = response.ok ? data : data.detail;
        let outcome = 'HTTP ' + response.status;
        if (packet?.receipt && /^[a-f0-9]{32}$/.test(packet.receipt.id) && op.reader) {
          const check = await fetch(new URL('/edgek/crystal-compute/receipts/' + packet.receipt.id, boundOrigin),
            {headers:{Authorization:headers.Authorization}, signal:controller.signal, redirect:'error', credentials:'omit', cache:'no-store'});
          const stored = await check.json();
          if (!check.ok || !/^[a-f0-9]{64}$/.test(packet.sha256) || stored.sha256 !== packet.sha256 ||
              JSON.stringify(canonical(stored.receipt)) !== JSON.stringify(canonical(packet.receipt))) {
            throw Error('Stored receipt verification failed.');
          }
          if (turn !== revision) return;
          outcome += ' · stored receipt verified · ' + stored.receipt.status;
          output.append(element('pre',JSON.stringify(stored,null,2)));
        } else if (op.evidence && response.ok) {
          if (data.surface !== page || !Array.isArray(data.faculties)) throw Error('Unexpected evidence scope.');
          showEvidence(output,data.faculties);
          outcome += ' · ' + data.faculties.length + ' faculty records';
        } else {
          output.append(element('pre',JSON.stringify(data,null,2)));
        }
        status.textContent = outcome;
      } catch (error) {
        if (turn === revision) status.textContent = 'Operation unavailable · ' + error.message;
      } finally {
        clearTimeout(timer);
        if (turn === revision) submit.disabled = false;
      }
    }
    select.addEventListener('change', setup);
    form.addEventListener('submit', execute);
    routeSignal?.addEventListener('abort', cancel, {once:true});
    setup();
    return () => {
      disposeReadings();
      cancel(); routeSignal?.removeEventListener('abort',cancel);
      form.removeEventListener('submit',execute);
      section.remove();
    };
  }
  window.BeastPageWorkloads = {mount};
})();
