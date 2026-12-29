// Each entry calls the owning gateway handler. Protected publication stays in its existing workflow.
(() => {
  const prefix = '/edgek/crystal-compute/';
  const read = (label, path) => ({label, path:'/edgek/' + path, method:'GET'});
  const review = (label, path, body) => ({
    label, path:prefix + path, method:body === undefined ? 'GET' : 'POST', body,
    reader:true, lab:path.startsWith('lab/')
  });
  const graph = review('Measure native dependency traversal', 'dependency-graph/measure',
    {nodes:1024, shape:'recent', edits:'one', seed:1});
  const ingest = review('Ingest a historical geometry checkpoint','geometry/restore',
    {geometry:'FULL', index:0, mode:'ingest', lineage:'ROOT'});
  const restore = review('Restore a geometric face', 'geometry/restore',
    {geometry:'FULL', index:0, mode:'restore', lineage:'ROOT'});
  const projection = review('Activate a BRACHIUM arm','projection',
    {"size": "64", "arm": "schedule", "dimension": 2, "coordinate": {"C": {"contract": "schedule:nonpreemptive,completed-deps,priority-desc,id-asc,lowest-worker"}, "F": {"predicate": "positive_faculty"}, "N": {"capability": "schedule", "domain": "positive"}, "T": {"generation": 1, "source": "5a47447e473bef870b3157bda466a8b9f8606bd3eae8df9437a605a224583d3c"}}});
  const material = review('Project a Commons bitplane arm', 'revisions/material/query',
    {revision:'origin', arm:'north', operation:'predicate'});
  const interfaces = review('Inspect retained code interfaces', 'science/interfaces', {module:'algebra'});
  const derivation = review('Verify a logical derivation', 'science/derivation',
    {left:'A', right:'B', side:'first', conclusion:'A'});
  const absence = review('Appraise capability inheritance', 'science/transfer', {stage:'withdraw', row:0});
  const falsify = review('Challenge a proposed relationship', 'science/falsify',
    {values:[2,3,6,11,18,27,38,51,66,83,102,123,146], budget:6});
  const closure = read('Inspect bound executors and missing routes', 'compute/grand-closure/reachability');
  const placement = review('Appraise ForgeKV placement', 'lab/placement', {case:0});
  const history = review('Recover a temporal checkpoint', 'lab/history', {case:0, epoch:0});
  const policy = review('Evaluate a storage policy offline', 'lab/dimensional-evaluation',
    {profile:'sparse', seed:41031, mode:'evaluate'});
  const decode = review('Evaluate a local neural sequence', 'lab/decode', {tokens:[7,17]});
  const adapter = review('Compile a local adapter plan', 'lab/adapter', {base:'qwen3:4b'});
  const receipts = read('Read compute receipts', 'compute/receipts');
  const forks = read('Inspect temporal forks', 'crystal-compute/forks');
  const physical = read('Read physical allocations', 'physical/ledger');
  const processes = read('Inspect kernel supervision', 'compute/bpf-runtime/status');
  const intervals = review('Measure verified interval reuse', 'science/intervals',
    {ranges:[[1,4],[2,5],[7,9]], repetitions:3, epoch:4});
  const witness = read('Read chain witness disposition', 'crystal-chain/witness');
  const kernels = ['x1','x3','x6','x7'].map(id =>
    review('Sample ' + id.toUpperCase() + ' in the review guest', 'lab/kernel/' + id, {samples:1, absent:false}));
  const trace = review('Read correlated request events', 'request-trace/{request}');
  const receipt = review('Verify a stored receipt', 'receipts/{receipt}');
  const topology = review('Read executor implementation identities', 'registered-review-executors');
  const activations = review('Resolve a dimensional activation', 'science/activation', {dimension:3, index:3, closure:true});
  const inherit = review('Verify inherited face eligibility', 'archive/inherit', {index:0});
  const continuity = review('Resume a committed frontier', 'revisions/material/continue', {computation:''});
  const observe = review('Evaluate a compiled frontier observer', 'revisions/material/observe', {computation:''});
  const successor = review('Verify a successor observation', 'revisions/material/observe-transition',
    {prior:'', successor:'', checkpoint:'', complete:false});
  const runHistory = review('Advance a temporal obligation', 'lab/advance', {case:0, epoch:0});
  const custody = review('Check custody of an intermediate receipt', 'lab/custody', {receipt:''});
  const world = review('Run an AETHER intervention', 'lab/world',
    {environment:'CAUSAL', lane:'FULL', seed:0, tick:8, intervention:'RAIN'});
  const surfaces = {
    studio:['Computational runtime', graph, closure],
    workspace:['Coding evidence', interfaces, read('Inspect agent runs','agent-runs'), trace],
    compatibility:['Interface and activation checks', interfaces, activations],
    source:['Source contracts', interfaces, review('Evaluate a supported expression','science/expression',{text:'result = (7 + 2) * (7 + 2)'}), derivation],
    'mission-journey':['Mission planning', read('Read the mission route','ide/mission-route?objective=Plan+a+mission')],
    mission:['Dependency schedule', review('Evaluate a dependency schedule','archive/schedule',{inputs:[1,2,3], gates:[[0,1],[1,2]], workers:2}), graph],
    models:['Local model execution', decode, review('Evaluate retained neural material','lab/neural-retrieval',{token:7, challenge:'normal'}), read('Inspect inference engines','inference-engines')],
    theorems:['Executable proof controls', derivation, falsify, observe],
    'compute-fabric':['Placement and execution', closure, topology, placement],
    'physical-plane':['Resource accounting', physical, read('Inspect Crystal KV restoration','kv-cache/restore-harness'), placement],
    'live-fabric':['Request custody', trace, receipt, custody],
    'compute-control':['Compute admission', activations, review('Request a routing nomination','lab/nominate',{percent:50}), policy],
    agents:['Specialist and adapter workloads', review('Appraise a specialist result','lab/specialist',{tokens:[7,17], completed:true}), adapter, intervals],
    review:['Claim and promotion evidence', falsify, derivation, trace],
    'grand-closure':['Governed composition', closure, absence, trace],
    trust:['Capability and witness checks', absence, witness, read('Inspect Memory Hull','memory-security')],
    memory:['Retained computation', continuity, history, review('Verify negative material','science/negative',{repeats:2}), review('Read the residue maintenance plan','archive/residue-plan')],
    evidence:['Receipt verification', receipt, trace, custody],
    crystallization:['Native computation and restoration', projection, material, ingest, restore, observe, intervals],
    commons:['Selective material retrieval', material, projection, restore, read('Inspect Commons custody','control-plane/commons')],
    map:['Dependency and geometric projection', graph, review('Project a historical layout','archive/layout',{history:'RETURN', prefix:0, layout:'GRID'}), read('Inspect lattice incidence','crystal-lattice/spine')],
    terminal:['Execution supervision', processes, read('Inspect permitted actions','ide/actions/manifest')],
    testing:['Executable verification', falsify, derivation, graph],
    tooling:['Compiler and compression tools', adapter, interfaces, read('Inspect compression tiers','compression/pipeline')],
    doctor:['Kernel diagnostics', processes, ...kernels],
    reality:['Bounded experimental workloads', world, policy, closure],
    providers:['Provider and transport bindings', read('Inspect generation adapters','compute/provider-adapters'), read('Inspect inference engines','inference-engines'), decode],
    system:['Host resources and transport', physical, processes, read('Inspect sealed KV residency','kv-cache/state')],
    atlas:['Implementation correspondence', topology, review('Inspect fused implementations','fusion-correspondence'), interfaces],
    worktrees:['Branch inheritance', forks, inherit, review('Trace historical eligibility','archive/historical-path',{epoch:0,path:0})],
    deploy:['Release witnesses', witness, read('Inspect reboot continuity','control-plane/reboot-continuity'), receipt],
    chronicle:['Temporal revisions', history, runHistory, successor, restore, forks],
    economy:['Cost and reuse measurements', intervals, read('Read measured compute savings','compute/savings-summary'), receipts],
    settings:['Runtime policy checks', policy, read('Inspect compute enforcement settings','compute')]
  };
  window.BeastPageOperations = Object.freeze(surfaces);
})();
