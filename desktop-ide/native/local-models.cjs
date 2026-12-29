// Private Unix-socket entrance to the workstation's local Ollama runtime.
const http = require('node:http');
const { Readable } = require('node:stream');
const { pipeline } = require('node:stream/promises');
const endpoint = 'http://127.0.0.1:11434';
const socket = process.argv[2];
process.umask(0o077);

async function installed(signal) {
  const response = await fetch(endpoint + '/api/tags', { signal, redirect: 'error' });
  if (!response.ok) throw new Error('Model inventory unavailable');
  const { models } = await response.json();
  return models.filter(model => !model.remote_model && !model.remote_host &&
    !/(:|-|\/)cloud($|[:/])/i.test(model.name) && model.size > 0);
}

async function handle(req, res) {
  const disconnected = new AbortController();
  res.once('close', () => disconnected.abort());
  const signal = AbortSignal.any([AbortSignal.timeout(300000), disconnected.signal]);
  function fail(status) { res.writeHead(status).end(); }
  if (req.method === 'GET' && req.url === '/api/tags') {
    const models = await installed(signal);
    res.writeHead(200, {'Content-Type':'application/json'}).end(JSON.stringify({models}));
    return;
  }
  const read = req.method === 'GET' && ['/api/ps','/api/version'].includes(req.url);
  const inference = req.method === 'POST' && ['/api/chat','/api/generate','/api/show','/v1/chat/completions'].includes(req.url);
  if (!read && !inference) return fail(404);
  let body;
  if (inference) {
    let size = 0;
    const parts = [];
    for await (const part of req) {
      size += part.length;
      if (size > 16 * 1024 * 1024) return fail(413);
      parts.push(part);
    }
    body = Buffer.concat(parts);
    let payload;
    try { payload = JSON.parse(body); } catch { return fail(400); }
    const model = payload?.model || payload?.name;
    if (!(await installed(signal)).some(m => m.name === model)) return fail(403);
    if (req.url !== '/api/show') {
      const response = await fetch(endpoint + '/api/show', {
        method:'POST', body:JSON.stringify({model}), headers:{'Content-Type':'application/json'}, signal, redirect:'error'
      });
      if (!response.ok) return fail(502);
      const info = await response.json();
      if (info.remote_model || info.remote_host || !info.model_info?.['general.architecture']) return fail(403);
    }
  }
  const upstream = await fetch(endpoint + req.url, {
    method: req.method, headers: {'Content-Type':'application/json'}, body, signal, redirect:'error'
  });
  res.writeHead(upstream.status, {'Content-Type':upstream.headers.get('content-type') || 'application/json'});
  if (upstream.body) await pipeline(Readable.fromWeb(upstream.body), res);
  else res.end();
}
const server = http.createServer((req,res) => handle(req,res).catch(() => {
  if (!res.headersSent) res.writeHead(502);
  res.end();
}));
server.listen(socket);
