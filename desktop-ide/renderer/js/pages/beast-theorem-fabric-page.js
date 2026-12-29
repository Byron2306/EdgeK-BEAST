(() => {
  function renderer() {
    const node = document.createElement('section');
    node.className = 'beast-page';
    const title = document.createElement('h2');
    title.textContent = 'Runtime correspondence';
    const form = document.createElement('form');
    const label = document.createElement('label');
    label.textContent = 'Evidence reader token ';
    const token = document.createElement('input');
    token.type = 'password';
    token.required = true;
    token.autocomplete = 'off';
    label.append(token);
    const button = document.createElement('button');
    button.textContent = 'Read evidence';
    const view = document.createElement('select');
    view.setAttribute('aria-label', 'Evidence register');
    view.add(new Option('Twelve theorems', 'theorem'));
    view.add(new Option('Native fusion', 'fusion'));
    view.add(new Option('Faculties', 'faculty'));
    view.add(new Option('Request trace', 'trace'));
    view.add(new Option('Review executors', 'executors'));
    const identity = document.createElement('input');
    identity.setAttribute('aria-label', 'Request identity');
    identity.placeholder = 'Request identity';
    identity.maxLength = 128;
    identity.hidden = true;
    view.addEventListener('change', () => {
      identity.hidden = view.value !== 'trace';
      identity.required = !identity.hidden;
    });
    form.append(view, identity, label, button);
    const status = document.createElement('p');
    status.setAttribute('role', 'status');
    const list = document.createElement('div');
    node.append(title, form, status, list);
    let disposed = false;
    async function load(event) {
      event.preventDefault();
      const origin = new URL(BeastRuntime.gatewayUrl);
      list.replaceChildren();
      if (origin.protocol !== 'https:' && !['localhost', '127.0.0.1', '[::1]'].includes(origin.hostname)) {
        status.textContent = 'A remote evidence gateway requires HTTPS.';
        return;
      }
      const headers = {Authorization: 'Bearer ' + token.value};
      token.value = '';
      button.disabled = true;
      status.textContent = 'Reading the proof register…';
      try {
        const kind = view.value;
        const path = kind === 'trace' ? 'request-trace/' + encodeURIComponent(identity.value) : kind === 'executors' ? 'registered-review-executors' : kind + '-correspondence';
        const records = await BeastRuntime.request('/edgek/crystal-compute/' + path,
          {headers, preferFetch:true, attempts:1, cacheTtl:0, dedupe:false});
        if (disposed) return;
        for (const row of records) {
          const card = document.createElement('details');
          card.className = 'beast-card';
          const heading = document.createElement('summary');
          if (kind === 'trace' || kind === 'executors' || kind === 'fusion') {
            heading.textContent = kind === 'trace' ? row.source + ' · ' + row.stage : row.id;
            const details = document.createElement('pre');
            details.style.whiteSpace = 'pre-wrap';
            details.textContent = JSON.stringify(kind === 'trace' ? {receipt: row.receipt, ...row.detail} : row, null, 2);
            card.append(heading, details);
            list.append(card);
            continue;
          }
          if (kind === 'faculty') {
            heading.textContent = row.name;
            card.append(heading);
            const measurement = row.runtime_measurement;
            const lines = [row.observation, ...(row.current_review_events ? ['Current review events · ' + JSON.stringify(row.current_review_events)] : []), 'Candidate qualification · ' + row.candidate_level,
              'Configured · ' + (row.configured == null ? 'unknown' : row.configured ? 'yes' : 'no'),
              measurement ? measurement.successful_verified_requests + ' ' + row.measurement_unit : 'Invocation count unavailable',
              'Last success · ' + (measurement?.last_success_utc ?? 'unobserved'),
              'Last pipeline verification failure · ' + (measurement?.last_pipeline_verification_failure_utc ?? 'unobserved'),
              'Contribution · ' + row.contribution,
              'Theorem observations · ' + (row.theorem_witnesses.join(', ') || 'unverified'),
              'Last runtime receipt · ' + (measurement?.last_receipt?.sha256 ?? 'unobserved'),
              'Review evidence · ' + (row.receipt ? row.receipt + ' · ' + row.review_evidence_sha256 : 'unavailable'),
              'Dependencies · ' + row.dependencies.join(', '), row.limitations,
              ...Object.entries(row.current_sources || {}).map(([path, pin]) => 'Running source · ' + path + ' · ' + pin),
              ...Object.entries(row.source).map(([path, pin]) => 'Ancestral or R6 source · ' + path + ' · ' + pin)];
            for (const text of lines) {
              const detail = document.createElement('p');
              detail.textContent = text;
              detail.style.overflowWrap = 'anywhere';
              card.append(detail);
            }
            list.append(card);
            continue;
          }
          heading.textContent = row.symbol + ' · ' + row.historical_IDE_label + ' · ' + row.formal;
          const statement = document.createElement('pre');
          statement.style.whiteSpace = 'pre-wrap';
          statement.textContent = row.statement;
          card.append(heading, statement);
          for (const text of [row.model_notes, row.r7_observation, row.implementation, row.observed_behavior, row.limitation, 'Receipt · ' + row.receipt, 'Runtime correspondence · ' + row.implementation_correspondence,
                              row.source + ' · SHA-256 ' + row.source_sha256, 'R6 proof run · SHA-256 ' + row.evidence_sha256, 'R7 proof run · SHA-256 ' + row.r7_coq_evidence, 'R7 observation · ' + JSON.stringify(row.r7_review_evidence)]) {
            const detail = document.createElement('p');
            detail.style.overflowWrap = 'anywhere';
            detail.textContent = text;
            card.append(detail);
          }
          list.append(card);
        }
        status.textContent = records.length + (kind === 'theorem' ? ' formal results' : kind === 'trace' ? ' recorded events' : ' register entries');
      } catch (error) {
        status.textContent = 'Evidence unavailable. ' + error.message;
      } finally {
        button.disabled = false;
      }
    }
    form.addEventListener('submit', load);
    return {node, dispose() { disposed = true; token.value = ''; form.removeEventListener('submit', load); }};
  }
  window.BeastTheoremFabricPage = {renderer};
})();
