import React from 'react';
import { act, render } from '@testing-library/react';
import LiveCoach from './LiveCoach';
import useAudioOutput from '../useAudioOutput';
import useLocalRadio from '../useLocalRadio';
import useSpotter from '../useSpotter';

jest.mock('../useAudioOutput');
jest.mock('../useLocalRadio');
jest.mock('../useSpotter');
let result, output, current, check, calls;
const originalFetch = global.fetch;
const initialTime = 1000000;
const target = () => ({ schema_version: 1, game: 'iracing', run_id: 'run', generation: 2, lap: 7, corner_id: 'C2',
  observed_pct: .3, next_corner_pct: .5, issued_at_s: 1000, source_observed_at_s: 1000, start_by_s: 1005, expires_at_s: 1020,
  available: true, completed_at: 995, comparison_token: null });
const response = () => ({ note: { id: 'question', context: { snapshot: { run_id: 'run' },
  local_question: { topic: 'slip_recent', playback_check: { slip_target: target() } } } }, audio_parts: ['clip'] });
beforeEach(() => {
  jest.useFakeTimers(); jest.setSystemTime(initialTime); localStorage.clear(); calls = [];
  output = { play: jest.fn(async () => true), stop: jest.fn(), refresh: jest.fn(), isPlaying: false, standby: false, volume: 1, muted: false };
  useAudioOutput.mockReturnValue(output);
  useLocalRadio.mockImplementation(options => { result = options.onResult; return { phase: 'idle', busy: false, engine: { owner: 'owner' } }; });
  useSpotter.mockReturnValue({ enabled: false, view: null, settings: { voice: 'Fenrir', voice_packs: {} } });
  current = { connected: true, snapshot: { run_id: 'run', lap_number: 7, distance_pct: .31, session_time: 100 },
    slip_question_scope: { game: 'iracing', run_id: 'run', generation: 2, lap: 7, corner_id: 'C2',
      observed_at: 1000, next_corner_pct: .5, corner_in_progress: false },
    slip_question: { state: 'completed', validity: 'PROVISIONAL', run_id: 'run', generation: 2, lap: 7, corner_id: 'C2', completed_at: 995 } };
  check = { valid: true, slip_target: target() };
  global.fetch = jest.fn(async (url, options) => {
    calls.push({ url, body: options?.body ? JSON.parse(options.body) : null });
    return { ok: true, json: async () => url.endsWith('/status') ? current : url.endsWith('/readback-check') ? check : { notes: [] } };
  });
});
afterEach(() => { global.fetch = originalFetch; jest.useRealTimers(); });
async function mount() {
  render(<LiveCoach apiBase="http://test" visible>{() => null}</LiveCoach>);
  await act(async () => {});
}

test('standalone slip always checks the server, then cancels playback when the current corner changes', async () => {
  await mount(); await act(async () => { await result(response(), () => true); });
  expect(calls.some(c => c.url.endsWith('/readback-check'))).toBe(true);
  expect(output.play).toHaveBeenCalledTimes(1);
  const options = output.play.mock.calls[0][2]; expect(options.valid()).toBe(true);
  current = { ...current, snapshot: { ...current.snapshot, distance_pct: .5 },
    slip_question_scope: { ...current.slip_question_scope, corner_id: 'C3', observed_at: 1001.2 } };
  await act(async () => jest.advanceTimersByTime(1200));
  expect(options.whilePlaying()).toBe(false);
});

test('missing or rejected server guards never play an old slip reply', async () => {
  await mount();
  for (const value of [{ valid: false }, { valid: true }, { valid: true, slip_target: { ...target(), next_corner_pct: null } }]) {
    check = value; await act(async () => { await result(response(), () => true); });
  }
  expect(output.play).not.toHaveBeenCalled();
  expect(calls.filter(c => c.url.endsWith('/delivery')).every(c => c.body.event === 'cancelled')).toBe(true);
});

test('playing answer continues after the start deadline with fresh unchanged scope', async () => {
  await mount(); await act(async () => { await result(response(), () => true); });
  const options = output.play.mock.calls[0][2];
  for (let i = 1; i <= 5; i += 1) {
    current = { ...current, slip_question_scope: { ...current.slip_question_scope, observed_at: 1000 + i * 1.2 } };
    await act(async () => jest.advanceTimersByTime(1200));
    expect(options.whilePlaying()).toBe(true);
  }
  expect(options.valid()).toBe(false);
  expect(options.startDeadline).toBe(1005000);
});

test('ordinary local answers retain their existing playback without slip guard requests', async () => {
  await mount(); const normal = response(); normal.note.context.local_question = { topic: 'fuel' };
  await act(async () => { await result(normal, () => true); });
  expect(output.play).toHaveBeenCalledTimes(1);
  expect(calls.some(c => c.url.endsWith('/readback-check'))).toBe(false);
  expect(output.play.mock.calls[0][2].valid()).toBe(true);
});
