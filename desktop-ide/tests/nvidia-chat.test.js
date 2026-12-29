const { test } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { once } = require('node:events');
const { createHandler } = require('../native/nvidia-chat.cjs');

test('hosted chat forwards a listed text request to the fixed origin after relay authentication', async t => {
  const calls = [];
  const handler = createHandler({
    token:'test-relay', models:new Set(['test-model']), credential:() => 'fixture-only',
    send:async (url, options) => {
      calls.push({url, options});
      return Response.json({model:'test-model', choices:[{message:{content:'test'}}]});
    }
  });
  const server = http.createServer(handler).listen(0,'127.0.0.1');
  await once(server, 'listening');
  t.after(() => server.close());
  const endpoint = 'http://127.0.0.1:' + server.address().port + '/v1/chat/completions';
  const body = {model:'test-model',messages:[{role:'user',content:'test'}],max_tokens:16};
  function post(payload, token='test-relay') {
    return fetch(endpoint, {method:'POST',headers:{Authorization:'Bearer ' + token},body:JSON.stringify(payload)});
  }
  assert.equal((await post(body,'wrong')).status,403);
  assert.equal((await post({...body,model:'unknown'})).status,400);
  assert.equal((await post({...body,endpoint:'http://localhost'})).status,400);
  assert.equal((await post({...body,messages:[{role:'user',content:[{image_url:'http://localhost'}]}]})).status,400);
  assert.equal((await (await post(body)).json()).model,'test-model');
  assert.equal(calls.length,1);
  assert.equal(calls[0].url,'https://integrate.api.nvidia.com/v1/chat/completions');
  assert.equal(calls[0].options.redirect,'error');
  assert.equal(calls[0].options.headers.Authorization,'Bearer fixture-only');
});
