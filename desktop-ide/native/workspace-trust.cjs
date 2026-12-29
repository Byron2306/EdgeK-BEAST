// One trust record for the disposable IDE workspace, outside the container.
const http = require('node:http');
const {createWorkspaceTrustHost} = require('../main/workspace-trust-host.js');
const [socket, stateDir] = process.argv.slice(2);
const root = '/review';
process.umask(0o077);
const host = createWorkspaceTrustHost({
  app:{getPath:() => stateDir}, getActiveWorkspaceRoot:() => root
});
http.createServer((req, res) => {
  const reply = (status, value) => res.writeHead(status, {'Content-Type':'application/json'}).end(JSON.stringify(value));
  try {
    let receipt;
    if (req.method === 'GET' && req.url === '/') receipt = host.snapshot(root);
    else if (req.method === 'POST' && ['/trusted','/restricted'].includes(req.url)) {
      receipt = host.setMode({workspaceRoot:root, mode:req.url.slice(1), reason:'Explicit workstation IDE decision.'});
    } else return reply(404, {});
    const {statePath, ...visible} = receipt;
    reply(200, visible);
  } catch { reply(503, {error:'Workspace trust store unavailable'}); }
}).listen(socket);
