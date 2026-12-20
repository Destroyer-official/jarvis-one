import assert from 'node:assert/strict';
import test from 'node:test';
import { liveMessages } from './live-messages.mjs';

test('history sync and malformed batches never dispatch commands', () => {
  const messages = [{ key: { id: 'historic' } }];
  for (const event of [null, {}, { type: 'notify', messages: {} }, { type: 'append', messages }]) {
    assert.deepEqual(liveMessages(event), []);
  }
});

test('preserve live batch order and require IDs for deduplication', () => {
  const first = { key: { id: 'a' } };
  const last = { key: { id: 'b' } };
  const messages = [null, first, {}, { key: { id: ' ' } }, last];
  assert.deepEqual(liveMessages({ type: 'notify', messages }), [first, last]);
});

import { canProbeAfterTimeout } from './live-messages.mjs';

test('only pure network timeouts qualify for one delayed probe', () => {
  const batch = Array.from({length: 10}, () => ({reason: 'close_408'}));
  assert.equal(canProbeAfterTimeout(batch, false), true);
  assert.equal(canProbeAfterTimeout(batch, true), false);
  for (const reason of ['close_401', 'close_428', 'start_failed']) {
    assert.equal(canProbeAfterTimeout([...batch, {reason}], false), false);
  }
});
