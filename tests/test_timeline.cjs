const assert = require('node:assert/strict');
const {shift, resize, activeMasks, waveformPeaks} = require('../web/timeline.js');
assert.deepEqual(waveformPeaks([0, -.5, .25, 1], 2), [.5, 1]);
assert.deepEqual(shift(2, 4, 1, 10), {start: 3, end: 5});
assert.deepEqual(shift(2, 4, -9, 10), {start: 0, end: 2});
assert.deepEqual(shift(2, 4, 99, 10), {start: 8, end: 10});
assert.deepEqual(shift(0, 1.25, .3334, 10), {start: .333, end: 1.583});
assert.equal(shift(2, 11, 0, 10), null);
assert.equal(shift(2, 2, 0, 10), null);
console.log('Timeline movement stays within video and preserves duration');

const masks = [{start: 1, end: 2}, {start: 2, end: null}];
assert.deepEqual(activeMasks(masks, .5, 4), []);
assert.deepEqual(activeMasks(masks, 1, 4), [masks[0]]);
assert.deepEqual(activeMasks(masks, 2, 4), [masks[1]]);
assert.deepEqual(activeMasks(masks, 4, 4), []);

assert.deepEqual(resize(2, 4, -9, 10, 'start'), {start: 0, end: 4});
assert.deepEqual(resize(2, 4, 99, 10, 'start'), {start: 3.95, end: 4});
assert.deepEqual(resize(2, 4, -99, 10, 'end'), {start: 2, end: 2.05});
assert.deepEqual(resize(2, 4, 99, 10, 'end'), {start: 2, end: 10});
assert.equal(resize(2, 4, 1, 10, 'bad'), null);
