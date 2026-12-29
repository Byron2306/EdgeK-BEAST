// Paths identify exact fields in existing BEAST read models. A trailing # counts reported entries.
(() => {
  const definitions = {
    studio:['compute',['Execution mode','mode'],['Compute receipts','receipts']],
    workspace:['ide/snapshot',['Gateway workspace','workspace_root'],['Code Cortex status','code_cortex.status']],
    compatibility:['ide/tooling-snapshot',['Syntax service','syntax.status'],['Configured MCP servers','mcp.configured_server_count']],
    source:['ide/sourceplan/lifecycle',['Plan identity','plan_id'],['Lifecycle response','ok'],['Disposition','error']],
    'mission-journey':['ide/mission-route?objective=Plan+a+mission',['Planned steps','route#'],['Approval required','approval_required']],
    mission:['mission-lattice/summary',['Verified mission cells','verified_cell_count'],['Promotion cells','promotion_cell_count']],
    models:['ide/model-inventory',['Inventory entries','count'],['Default lane','default_id'],['Inventory timestamp','generated_at']],
    theorems:['crystal-compute/r24c/status',['R24C bridge available','available'],['Native implementation ready','native_ready']],
    'compute-fabric':['compute/grand-closure/reachability',['Bound executors','executor_routes#'],['Observed governed runs','metadata.runs'],['Last closure digest','metadata.last_closure_digest']],
    'physical-plane':['physical/ledger',['Committed leases','active_lease_count'],['Recorded leases','lease_count']],
    'live-fabric':['sensorium/state',['Published events','sequencer.published'],['Retained events','sequencer.retained'],['Displaced events','sequencer.displaced']],
    'compute-control':['control-plane/services',['Published services','published_services#'],['Service registry digest','registry_digest']],
    agents:['agent-runs',['Recorded agent runs','count'],['Run workspace','workspace_root']],
    review:['evidence-bus/query?limit=5',['Matching receipts','match_count'],['Receipts returned','receipts#']],
    'grand-closure':['compute/grand-closure/reachability',['Bound executors','executor_routes#'],['Missing executors','metadata.missing_executor_routes#'],['Latest closure','metadata.last_closure_digest']],
    trust:['memory-security?verify=true',['Verified sidecars','memory_hull.verified_sidecars'],['Failed sidecars','memory_hull.failed_sidecars'],['Seal key present','residue_seal.key_exists']],
    memory:['memory/stack',['Reported layers','layers#'],['Truth stores','truth_stores#'],['Retrieval views','retrieval_views#']],
    evidence:['evidence-bus/query?limit=5',['Matching evidence receipts','match_count'],['Index location','index_path']],
    crystallization:['crystal-chain',['Recorded blocks','block_count'],['Verified head','head_hash'],['Chain verification','valid']],
    commons:['control-plane/commons',['Stored chunks','chunk_store.chunks'],['Chunk store bytes','chunk_store.bytes'],['Registered artifacts','artifact_registry.count']],
    map:['mission-lattice/summary',['Lattice cells','cell_count'],['Verified cells','verified_cell_count']],
    terminal:['ide/actions/manifest',['Registered actions','count'],['Action manifest version','version']],
    testing:['ide/tooling-snapshot',['Pytest available','linting.has_pytest'],['Desktop smoke available','linting.has_desktop_smoke']],
    tooling:['ide/tooling-snapshot',['Syntax status','syntax.status'],['MCP service','mcp.status'],['MCP server count','mcp.configured_server_count']],
    doctor:['ide/system-snapshot',['Listening ports','summary.listening_ports'],['Observed processes','summary.processes_total'],['System monitor available','psutil_available']],
    reality:['ide/phase-evidence',['X2 archive match','sources.sensorium.status'],['AF_XDP archive match','sources.xdp.status'],['X8 archive match','sources.prism.status']],
    providers:['inference-engines',['Registered engines','engines#'],['Cache backends','cache_backends#']],
    system:['physical/ledger',['Active leases','active_lease_count'],['Physical pools','pools#']],
    atlas:['ide/integrations',['Registered capabilities','capabilities#'],['Catalog status','status']],
    worktrees:['ide/worktree-mission/list',['Worktree tasks','count'],['Resolved workspace','workspace_root']],
    deploy:['crystal-chain/witness',['Witness verdict','audit.verdict'],['Promotion allowed','audit.promotion_allowed'],['Witness records','state.record_count']],
    chronicle:['chronicle?limit=8',['Matching events','total_matches'],['Returned events','count']],
    economy:['compute/metrics',['Sampled plans','sample_size'],['Observed tokens','observed_total_tokens'],['Estimated avoidable tokens','estimated_avoidable_total_tokens']],
    settings:['compute',['Configured compute mode','mode'],['Enforcement','enforcing']]
  };
  function fieldValue(data, field) {
    const count = field.endsWith('#');
    const key = count ? field.slice(0,-1) : field;
    const value = key.split('.').reduce((obj,part) => obj?.[part],data);
    if (value == null) return 'Unreported';
    if (count) return typeof value === 'object' ? String(Object.keys(value).length) : 'Unreported';
    return typeof value === 'object' ? JSON.stringify(value) : String(value);
  }
  function mount(parent,page,signal) {
    const [path,...fields] = definitions[page];
    const root = document.createElement('section');
    const grid = document.createElement('dl');
    grid.className = 'surface-readings';
    const values = fields.map(([label,field])=>{
      const term = document.createElement('dt'), value = document.createElement('dd');
      term.textContent = label;value.textContent = 'Loading…';value.dataset.field = field;
      grid.append(term,value);return value;
    });
    const source = document.createElement('small');
    const refresh = document.createElement('button');
    refresh.type='button'; refresh.textContent='Refresh readings'; refresh.className='beast-button';
    root.append(grid,source,refresh);parent.append(root);
    let active=true;
    async function update() {
      const origin = BeastRuntime.gatewayUrl;
      refresh.disabled=true;
      try {
        if(window.BeastDesktopBridge?.demoMode) throw Error('Demo mode');
        const result = await BeastRuntime.request('/edgek/'+path,{signal,cacheTtl:0,dedupe:false,attempts:1,timeoutMs:12000});
        if (!active || signal?.aborted) return;
        if (origin!==BeastRuntime.gatewayUrl) throw Error('Gateway changed during read');
        values.forEach((value,index)=>value.textContent=fieldValue(result,fields[index][1]));
        source.textContent = 'GET /edgek/' + path + ' · read ' + new Date().toISOString();
      } catch(error) {
        if (!active || signal?.aborted) return;
        values.forEach(value=>value.textContent='Unavailable');
        source.textContent='GET /edgek/'+path+' · '+error.message;
      } finally { if(active)refresh.disabled=false; }
    }
    refresh.addEventListener('click',update);
    void update();
    return ()=>{active=false;refresh.removeEventListener('click',update);};
  }
  function kvRows(state) {
    const archived = state.liveFabric?.archivedKV;
    const catalog = state.fabricReadings?.engines?.data;
    const residency = state.fabricReadings?.kv?.data;
    const rows = [];
    if (archived?.receipt) rows.push(['llama.cpp prompt cache (historical)', archived]);
    for (const row of catalog?.cache_backends || []) {
      rows.push([row.cache_backend_id, {status: row.configured === true ? 'Configured' :
        row.configured === false ? 'Unconfigured' : 'Unreported', authority:row.role}]);
    }
    for (const [engine,count] of Object.entries(residency?.blocks_by_engine || {})) {
      rows.push([engine,{status:'Transport ledger',reuse:String(count)+' blocks',authority:'cache residency'}]);
    }
    return rows;
  }
  window.BeastSurfaceReadings = {mount,kvRows};
})();
