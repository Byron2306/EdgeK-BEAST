// The launcher opts into this socket for explicit workstation NIM calls only.
const http = require('node:http');
const { readFileSync } = require('node:fs');
const { homedir } = require('node:os');
const { join } = require('node:path');
const { Readable } = require('node:stream');
const { pipeline } = require('node:stream/promises');

function createHandler({token, models, credential, send = fetch}) {
  let active = 0;
  return async (req, res) => {
    const refuse = status => res.writeHead(status).end();
    if (req.method !== 'POST' || req.url !== '/v1/chat/completions') return refuse(404);
    if (req.headers.authorization !== 'Bearer ' + token) return refuse(403);
    if (active >= 2) return refuse(429);
    active++;
    const closed = new AbortController();
    res.once('close', () => closed.abort());
    try {
      const parts = [];
      let size = 0;
      for await (const part of req) {
        size += part.length;
        if (size > 512 * 1024) return refuse(413);
        parts.push(part);
      }
      let body;
      try { body = JSON.parse(Buffer.concat(parts)); } catch { return refuse(400); }
      if (!models.has(body?.model) || !Array.isArray(body.messages) ||
          !body.messages.length || !body.messages.every(m => m && ['system','user','assistant'].includes(m.role) && typeof m.content === 'string') ||
          !Number.isInteger(body.max_tokens) || body.max_tokens < 1 || body.max_tokens > 16384) return refuse(400);
      const allowed = ['model','messages','temperature','seed','max_tokens','stream','stream_options','structured_outputs','chat_template_kwargs','response_format'];
      if (Object.keys(body).some(k => !allowed.includes(k))) return refuse(400);
      const key = credential();
      if (!key) return refuse(401);
      const upstream = await send('https://integrate.api.nvidia.com/v1/chat/completions', {
        method:'POST', redirect:'error', signal:AbortSignal.any([closed.signal, AbortSignal.timeout(120000)]),
        headers:{Authorization:'Bearer ' + key,'Content-Type':'application/json'}, body:JSON.stringify(body)
      });
      res.writeHead(upstream.status, {'Content-Type':upstream.headers.get('content-type') || 'application/json'});
      if (upstream.body) await pipeline(Readable.fromWeb(upstream.body), res);
      else res.end();
    } catch {
      if (!res.headersSent) res.writeHead(502);
      res.end();
    } finally { active--; }
  };
}
module.exports = {createHandler};
if (require.main === module) {
  const [socket, tokenFile, listingFile] = process.argv.slice(2);
  process.umask(0o077);
  const handler = createHandler({
    token:readFileSync(tokenFile, 'utf8').trim(),
    models:new Set(JSON.parse(readFileSync(listingFile))),
    credential:() => readFileSync(join(homedir(), '.config/beast/keys/nvidia_nim'), 'utf8').trim()
  });
  http.createServer(handler).listen(socket);
}
