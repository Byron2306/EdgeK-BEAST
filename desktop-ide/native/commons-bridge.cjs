// Three fixed workstation origins. The only POST is the verifier's nonce challenge.
const http = require('node:http');
const path = require('node:path');
const allowedRead = /^\/(?:health|\.well-known\/beast-commons\.json|v1\/node|v1\/buckets(?:\?limit=200|\/[\w.-]+\/[\w.-]+\/revisions)?)$/;
async function handle(port, req, res) {
  const challenge = req.method === 'POST' && req.url === '/v1/discovery/challenge';
  if (!challenge && !(req.method === 'GET' && allowedRead.test(req.url))) return res.writeHead(403).end();
  const parts = [];
  let size = 0;
  for await (const part of req) {
    size += part.length;
    if (size > 4096) return res.writeHead(413).end();
    parts.push(part);
  }
  const upstream = await fetch('http://127.0.0.1:' + port + req.url, {
    method:req.method, headers:{'Content-Type':'application/json'}, redirect:'error',
    signal:AbortSignal.timeout(3500), body:challenge ? Buffer.concat(parts) : undefined
  });
  const chunks = [];
  let bytes = 0;
  for await (const part of upstream.body) {
    bytes += part.length;
    if (bytes > 2 * 1024 * 1024) throw Error('Response exceeds limit');
    chunks.push(part);
  }
  res.writeHead(upstream.status, {'Content-Type':'application/json'}).end(Buffer.concat(chunks));
}
for (const port of [8111,8112,8113]) {
  http.createServer((req,res) => handle(port,req,res).catch(() => res.writeHead(502).end()))
    .listen(path.join(process.argv[2], 'commons-' + port + '.sock'));
}
