const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const Subtitles = require('../web/subtitles.js');

async function run() {
  const source = fs.readFileSync(`${__dirname}/../web/voice.js`, 'utf8');
  const start = source.indexOf("editorAction('translateSourceText'");
  const end = source.indexOf("editorAction('textNow'", start);
  assert.ok(start >= 0 && end > start);
  let action, sent;
  const elements = {targetLanguage: {value: 'English'}, subtitleSource: {value: 'original SRT'}};
  const context = {
    editorAction: (id, fn) => { assert.equal(id, 'translateSourceText'); action = fn; },
    requireEditor: () => {}, sameEditorContext: () => true,
    currentEditorContext: () => ({video: 'video', target: elements.targetLanguage.value}),
    cues: [{start: 1, end: 2, text: 'Old translation'}], selectedCue: 0,
    sourceCues: [{start: 0, end: .9, text: 'other'}, {start: 1, end: 2, text: '原文'}],
    Subtitles, instant: {value: 'Old translation'}, editorStatus: {},
    document: {getElementById: id => elements[id]},
    editorRequest: async (url, body) => { sent = {url, body}; return {text: 'New translation'}; },
  };
  vm.runInNewContext(source.slice(start, end), context);
  await action();
  assert.equal(sent.url, '/api/translate_text');
  assert.equal(sent.body.text, '原文');
  assert.equal(sent.body.target, 'English');
  assert.equal(context.instant.value, 'New translation');
  assert.equal(context.cues[0].text, 'Old translation');

  let finish;
  context.editorRequest = () => new Promise(resolve => { finish = resolve; });
  const pending = action();
  context.instant.value = 'User edit';
  finish({text: 'Stale translation'});
  await assert.rejects(pending, /đã đổi/);
  assert.equal(context.instant.value, 'User edit');
  context.sourceCues = [];
  await assert.rejects(action(), /Không có lời gốc/);
}

run().catch(error => { console.error(error); process.exitCode = 1; });
