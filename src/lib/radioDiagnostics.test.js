import { createRadioWait, observeRadioWait, snapshotRadioWait, observeRadioWindow, observeRadioPreparation, observeRadioMedia, observeRadioPath } from './radioDiagnostics';

test('queue observations are sampled counts with bounded values and detached snapshots', () => {
  const summary = createRadioWait('lap_time', 100);
  observeRadioWait(summary, 'overlap', 100);
  observeRadioWait(summary, 'audio_busy', 200);
  const snapshot = snapshotRadioWait(summary);
  expect(snapshot).toEqual({ scope: 'QUEUE_OBSERVATIONS', observations: 2, elapsed_ms: 100,
    first_seen_at: .1, clock: 'browser_wall_s',
    reasons: { overlap: 1, audio_busy: 1 }, last_reason: 'audio_busy' });
  observeRadioWait(summary, 'overlap', 300);
  expect(snapshot.observations).toBe(2);
  expect(snapshot.reasons.overlap).toBe(1);
  for (let i = 0; i < 70000; i += 1) observeRadioWait(summary, 'overlap', 999999);
  expect(snapshotRadioWait(summary).observations).toBe(65535);
  expect(snapshotRadioWait(summary).reasons.overlap).toBeLessThanOrEqual(65535);
  expect(snapshotRadioWait(summary).elapsed_ms).toBe(120000);
  observeRadioWait(summary, 'device_id', 1000000);
  expect(snapshotRadioWait(summary).last_reason).toBe('overlap');
});

test('only lap and personal best calls carry optional waiting diagnostics', () => {
  expect(createRadioWait('personal_best', 0)).toBeDefined();
  expect(createRadioWait('black', 0)).toBeUndefined();
  expect(snapshotRadioWait(undefined)).toBeUndefined();
  expect(snapshotRadioWait(createRadioWait('lap_time', 0))).toBeUndefined();
});

test('window diagnostics retain only finite bounded gate values and detached maxima', () => {
  const wait = createRadioWait('rank', 0, 4);
  observeRadioWait(wait, 'short_window', 50);
  observeRadioWindow(wait, 'brief', 4, 2, 3);
  const first = snapshotRadioWait(wait);
  observeRadioWindow(wait, 'brief', 5, 6, 3);
  expect(first.window).toEqual({ gate: 'brief', required_s: 4, available_s: 2, max_available_s: 2, learned_laps: 3 });
  expect(snapshotRadioWait(wait).window).toEqual({ gate: 'brief', required_s: 5, available_s: 6, max_available_s: 6, learned_laps: 3 });
  observeRadioWindow(wait, 'strict', Infinity, null, NaN);
  expect(snapshotRadioWait(wait).window).toEqual({ gate: 'strict', required_s: null, available_s: null, max_available_s: null, learned_laps: null });
  observeRadioWindow(wait, 'strict', 999, 999, 999);
  expect(snapshotRadioWait(wait).window).toEqual({ gate: 'strict', required_s: 120, available_s: 120, max_available_s: 120, learned_laps: 3 });
});

test('observed waits are independent of HTTP requests, real responses and media invocations', () => {
  const wait = createRadioWait('straight_brief', 0, 2, true);
  for (let i = 0; i < 197; i += 1) observeRadioWait(wait, 'preparing_audio', i);
  observeRadioPreparation(wait, 'requested', 1);
  observeRadioPreparation(wait, 'network_error', 100);
  expect(wait.preparation.response_ms).toBeUndefined();
  observeRadioPreparation(wait, 'requested', 500);
  observeRadioPreparation(wait, 'requested_response', 600);
  observeRadioPreparation(wait, 'ready', 601);
  observeRadioMedia(wait, { attempt_id: 'synthetic:1' });
  expect(snapshotRadioWait(wait)).toMatchObject({ observations: 197,
    preparation: { requests: 2, responses: 1, media_attempts: 1, response_ms: 600,
      first_requested_ms: 1, first_response_ms: 600, first_ended_ms: 100, ready_ms: 601,
      elapsed_clock: 'wall_ms' } });
});

test('scope observations distinguish disabled, no candidate and push-dispatch skip without inventing polls', () => {
  const summary = {};
  const disabled = observeRadioPath(summary, 'disabled', 0);
  const empty = observeRadioPath(summary, 'no_candidate', 1000);
  for (let i = 1001; i < 1099; i += 1) expect(observeRadioPath(summary, 'no_candidate', i)).toBeNull();
  const skip = observeRadioPath(summary, 'standby_skip', 2000);
  expect(disabled.reason).toBe('disabled'); expect(empty.reason).toBe('no_candidate');
  expect(skip).toMatchObject({ scope: 'SPOTTER_QUEUE', transport: 'websocket_push', reason: 'standby_skip',
    counts: { no_candidate: 98, standby_skip: 1 }, feedback_capacity: 512 });
  expect(observeRadioPath(summary, 'private_device', 101)).toBeNull();
});

test.each(['hazard_off_ahead', 'hazard_slow_ahead', 'formation_brief'])(
  'cached %s preserves the gate that prevented playback', key => {
    const wait = createRadioWait(key, 100);
    observeRadioWait(wait, 'overlap', 200);
    expect(snapshotRadioWait(wait)).toMatchObject({ last_reason: 'overlap', elapsed_ms: 100 });
  });
