// Run from the repository root with node tests/ara_runtime/playback.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const elements = {};
function lookup(key) {
  return elements[key] ||= {
    hidden: true, style: {}, dataset: {}, plays: 0, addEventListener() {},
    pause() {}, removeAttribute() {}, load() {},
    async play() { this.plays++; }
  };
}
const context = vm.createContext({
  window: {addEventListener() {}}, document: {querySelector: lookup},
  fetch: () => new Promise(() => {})
});
vm.runInContext(fs.readFileSync('ara_mcp/ara_runtime/static/ara.js', 'utf8'), context);
const speech = {mime:'audio/wav', base64:'AAAA'};
const video = lookup('#speaking'), audio = lookup('#voice');
context.playReply({speech, animation:'AAAA', animation_status:'ready'});
assert.equal(video.plays, 1);
assert.equal(audio.plays, 0);
video.onerror();
assert.equal(audio.plays, 1);
assert.equal(video.hidden, true);
audio.onended();
context.playReply({speech});
assert.equal(audio.plays, 2);
assert.equal(video.plays, 1);
