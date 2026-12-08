import { rememberLapStart, lapAlreadyStarted } from './lapDeliveryLedger';

test('only an actual start suppresses a deferred sibling', () => {
  const ledger = new Map();
  const original = { id: 'run:original', lap_delivery_key: 'run:lap:3' };
  const deferred = { ...original, id: 'run:deferred', deferred_lap: true };
  rememberLapStart(ledger, original, 'expired');
  expect(lapAlreadyStarted(ledger, deferred)).toBe(false);
  rememberLapStart(ledger, original, 'started');
  expect(lapAlreadyStarted(ledger, deferred)).toBe(true);
  expect(lapAlreadyStarted(ledger, { ...deferred, lap_delivery_key: 'next:lap:3' })).toBe(false);
});

test('lap start memory has a fixed bound and never mistakes generic calls for a lap', () => {
  const ledger = new Map();
  for (let i = 0; i < 300; i += 1) rememberLapStart(ledger, { id: `event:${i}`, lap_delivery_key: `run:lap:${i}` }, 'started');
  expect(ledger.size).toBe(128);
  expect(lapAlreadyStarted(ledger, { key: 'position', deferred_lap: true })).toBe(false);
  expect(ledger.has('run:lap:299')).toBe(true);
});

test('a started deferred sentence remains valid for itself', () => {
  const ledger = new Map();
  const event = { id: 'run:deferred', deferred_lap: true, lap_delivery_key: 'run:lap:3' };
  rememberLapStart(ledger, event, 'started');
  expect(lapAlreadyStarted(ledger, event)).toBe(false);
});
