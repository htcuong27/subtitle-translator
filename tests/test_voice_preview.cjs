const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function element() {
  return {
    handlers: {}, paused: true, currentTime: 0, src: 'voice.wav', value: '',
    addEventListener(type, listener) { this.handlers[type] = listener; },
    pause() { this.paused = true; },
    play() { this.paused = false; return Promise.resolve(); },
    removeAttribute() {},
  };
}

async function run() {
  const source = fs.readFileSync(`${__dirname}/../web/voice.js`, 'utf8');
  const start = source.indexOf("const voicePreview = document.getElementById('voicePreview');");
  const end = source.indexOf("const studioButton = document.getElementById('studioExportButton');", start);
  assert.ok(start >= 0 && end > start);
  const elements = Object.fromEntries(['voicePreview', 'voicePreviewStatus', 'previewVoice',
    'previewVoiceWithVideo', 'studioVoice', 'studioVolume'].map(id => [id, element()]));
  elements.studioVolume.value = '15';
  const videoElement = element();
  videoElement.volume = .8;
  let rejectPrevious;
  let plays = 0;
  elements.voicePreview.play = function () {
    this.paused = false;
    if (++plays === 1) return new Promise((_, reject) => { rejectPrevious = reject; });
    return Promise.resolve();
  };
  vm.runInNewContext(source.slice(start, end), {
    document: {getElementById: id => elements[id]}, videoElement,
    cues: [{start: 0, end: 3}], selectedCue: 0, Math,
  });
  elements.previewVoiceWithVideo.handlers.click();
  assert.equal(videoElement.volume, .15);
  videoElement.handlers.playing();
  elements.previewVoiceWithVideo.handlers.click();
  videoElement.handlers.playing();
  rejectPrevious(new Error('interrupted old playback'));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(videoElement.paused, false);
  assert.equal(elements.voicePreview.paused, false);
  elements.studioVolume.value = '40';
  elements.studioVolume.handlers.input();
  assert.equal(videoElement.volume, .4);
  assert.doesNotMatch(elements.voicePreviewStatus.textContent || '', /interrupted/);
  videoElement.currentTime = 3.2;
  videoElement.handlers.timeupdate();
  assert.equal(videoElement.currentTime, 3);
  assert.equal(videoElement.paused, true);
  assert.equal(elements.voicePreview.paused, true);
  assert.equal(videoElement.volume, .8);
  elements.studioVolume.value = '101';
  elements.previewVoiceWithVideo.handlers.click();
  assert.equal(videoElement.volume, .8);
  assert.match(elements.voicePreviewStatus.textContent, /0 đến 100/);
}

run().catch(error => { console.error(error); process.exitCode = 1; });
