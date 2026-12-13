import { act, renderHook } from '@testing-library/react';
import useSpotter from './useSpotter';
import { radioDiagnostic } from './lib/radioDiagnostics';

jest.mock('./lib/voiceLibrary', () => ({ ...jest.requireActual('./lib/voiceLibrary'), __esModule: true,
  default: () => ({ revision: 0, trackSelection: action => action() }) }));

const originalFetch = global.fetch, originalSocket = global.WebSocket;
const numeric = '2분 5초 0입니다.', fallback = '이번 랩 기록이 갱신됐습니다.';
const timing = (parts = 1) => ({ version: 1, basis: 'selected_audio_bytes', duration_s: parts * 1.4865,
  part_seconds: Array(parts).fill(1.4865), part_sha256: Array(parts).fill('a'.repeat(64)) });
const lap = (extra = {}) => ({ id: 'run:original', run_id: 'run', key: 'lap_time', serial: 1,
  priority: 1, engineer: 'spotter', immediate: true, brief: true, cached: false,
  text: numeric, spoken_text: numeric, lap_content: 'numeric_only', lap_delivery_key: 'run:lap:8',
  expires_in_ms: 3000, ...extra });
const frame = (events, radio = {}) => ({ type: 'spotter', active: true, occupied: false,
  raw_state: 1, state: 1, events: [], run_id: 'run', current_key: null,
  radio: { connected: true, run_id: 'run', events, quiet: true, brief_quiet: true,
    session_time: 1040, lap_number: 8, workload_in_s: 10, speech_hold_s: 0,
    lap_window: { safe: true, traffic: 'CLEAR' }, traffic: { nearby: [] }, ...radio } });
const response = result => ({ ok: true, status: 200, json: async () => result });
const preparedResponse = (extra = {}) => ({ event: { spoken_text: fallback, speech_source: 'selected_sentence',
  numeric_audio_missing: true, lap_content: 'fixed_only' }, audio_base64: 'ZmFsbGJhY2s=',
  audio_timing: timing(), dropped_parts: 0, ...extra });
let sockets, audio, delivery, manifest, renderResult;
beforeEach(() => {
  jest.useFakeTimers(); localStorage.clear(); sockets = []; delivery = jest.fn(); renderResult = preparedResponse();
  manifest = { voice: 'Fenrir', clips: Object.fromEntries(['test', 'left', 'right'].map(key =>
    [key, { audio_base64: key, text: key }])) };
  global.fetch = jest.fn(async url => response(url.includes('/render') ? renderResult : manifest));
  global.WebSocket = jest.fn(() => { const socket = { close: jest.fn() }; sockets.push(socket); return socket; });
  audio = { play: jest.fn(async (_a, _m, options) => { emit(options, 'started'); return true; }),
    setPriorityGate: jest.fn(), cancelPriority: jest.fn(), muted: false, volume: 1 };
});
afterEach(() => { global.fetch = originalFetch; global.WebSocket = originalSocket; jest.restoreAllMocks(); jest.useRealTimers(); });
const send = async data => act(async () => sockets[0].onmessage({ data: JSON.stringify(data) }));
const emit = (options, status, reason = '') => options.onStatus(status, reason,
  radioDiagnostic(options.diagnostics, 'media', status !== 'failed', { source_bytes: 6689, duration_s: 1.4865 }));
async function start(props = {}) {
  const view = renderHook(options => useSpotter('http://receipt-fixture', audio, { recordDelivery: delivery, ...options }), { initialProps: props });
  await act(async () => view.result.current.toggle());
  return view;
}
const rows = (id = 'run:original') => delivery.mock.calls.filter(([row]) => row.event_id === id);
const receipt = (words = fallback, source = 'selected_sentence', missing = true, parts = 1) => ({
  spoken_text: words, source, numeric_audio_missing: missing, retained_parts: parts });

test.each(['omitted', 'expired'])('started and completed retain the actual fallback after queue %s', async cleanup => {
  const view = await start(); await send(frame([lap()]));
  expect(audio.play).toHaveBeenCalledTimes(1);
  const options = audio.play.mock.calls[0][2];
  if (cleanup === 'expired') for (let i = 0; i < 12; i += 1) {
    act(() => jest.advanceTimersByTime(250)); await send(frame([lap()]));
  }
  await send(frame([]));
  act(() => emit(options, 'completed'));
  console.info('RENDER_RECEIPT_EVIDENCE ' + JSON.stringify({ cleanup, scope: 'mounted hook with mocked media and network',
    rows: rows().map(([row, status, reason]) => ({ ...row, status, reason })),
    display: { last_text: view.result.current.view.last_text, last_spoken_text: view.result.current.view.last_spoken_text } }));
  expect(rows().map(([, status]) => status)).toEqual(['started', 'completed']);
  for (const [row] of rows()) {
    expect(row.text).toBe(fallback); expect(row.rendered_audio).toEqual(receipt());
    expect(row.playback).toMatchObject({ attempt_id: options.diagnostics.attempt_id, source_bytes: 6689, duration_s: 1.4865 });
    expect(row.dropped_parts).toBe(0);
  }
  expect(Object.isFrozen(rows()[0][0].rendered_audio)).toBe(true);
  expect(view.result.current.view).toMatchObject({ last_text: numeric, last_spoken_text: fallback });
  view.unmount();
});

test.each(['interrupted', 'failed', 'muted', 'cancelled'])('%s after queue cleanup uses the invocation receipt', async status => {
  const view = await start(); await send(frame([lap()]));
  const options = audio.play.mock.calls[0][2]; await send(frame([]));
  act(() => emit(options, status, 'higher_priority'));
  expect(rows().at(-1)[0]).toMatchObject({ text: fallback, rendered_audio: receipt(),
    playback: { attempt_id: options.diagnostics.attempt_id } });
  expect(rows().at(-1)[1]).toBe(status); view.unmount();
});

test('voice selection and render-cache clearing cannot change a started receipt', async () => {
  const view = await start(); await send(frame([lap()]));
  const options = audio.play.mock.calls[0][2];
  await act(async () => view.result.current.changeSettings({ voice: 'Algieba' }));
  renderResult.event.spoken_text = '새 목소리의 다른 문장입니다.';
  renderResult.event.speech_source = 'reviewed_sentence'; renderResult.dropped_parts = 3;
  act(() => emit(options, 'completed'));
  expect(rows().map(([row]) => [row.text, row.rendered_audio, row.dropped_parts])).toEqual([
    [fallback, receipt(), 0], [fallback, receipt(), 0],
  ]);
  expect(view.result.current.view).toMatchObject({ last_text: numeric, last_spoken_text: fallback }); view.unmount();
});

test.each(['omitted', 'expired', 'voice_changed'])('no-start terminal cancellation after %s carries the prepared attempt receipt', async reason => {
  audio.play.mockImplementation((_a, _m, options) => new Promise(resolve => {
    options.signal.addEventListener('abort', () => { emit(options, 'cancelled', 'invalid'); resolve(false); });
  }));
  const view = await start(); await send(frame([lap()]));
  const options = audio.play.mock.calls[0][2];
  if (reason === 'expired') for (let i = 0; i < 12; i += 1) {
    act(() => jest.advanceTimersByTime(250)); await send(frame([lap()]));
  }
  if (reason === 'voice_changed') await act(async () => view.result.current.changeSettings({ voice: 'Algieba' }));
  else await send(frame([]));
  expect(rows()).toHaveLength(1);
  expect(rows()[0][0]).toMatchObject({ text: fallback, rendered_audio: receipt(), dropped_parts: 0,
    playback: { attempt_id: options.diagnostics.attempt_id } });
  expect(rows()[0][1]).toBe(reason === 'expired' ? 'expired' : 'cancelled');
  expect(rows().some(([, status]) => status === 'started')).toBe(false); view.unmount();
});

test('failed media retries capture fresh content and attempt identity without changing an old callback', async () => {
  audio.play.mockImplementationOnce(async (_a, _m, options) => { emit(options, 'failed', 'media_error'); return false; });
  const view = await start(); await send(frame([lap()]));
  const old = audio.play.mock.calls[0][2];
  renderResult = preparedResponse({ event: { spoken_text: numeric, speech_source: 'prepared_numeric', numeric_audio_missing: false, lap_content: 'numeric_only' }, dropped_parts: 2 });
  act(() => jest.advanceTimersByTime(500)); await send(frame([lap()]));
  expect(audio.play).toHaveBeenCalledTimes(2); const fresh = audio.play.mock.calls[1][2];
  expect(fresh.diagnostics.attempt_id).not.toBe(old.diagnostics.attempt_id);
  await send(frame([])); act(() => emit(fresh, 'completed')); act(() => emit(old, 'failed', 'late_media_error'));
  const oldRows = rows().filter(([row]) => row.playback.attempt_id === old.diagnostics.attempt_id);
  const newRows = rows().filter(([row]) => row.playback.attempt_id === fresh.diagnostics.attempt_id);
  expect(oldRows).toHaveLength(2); expect(newRows).toHaveLength(2);
  for (const [row] of oldRows) expect(row).toMatchObject({ text: fallback, rendered_audio: receipt(), dropped_parts: 0 });
  for (const [row] of newRows) expect(row).toMatchObject({ text: numeric, rendered_audio: receipt(numeric, 'prepared_numeric', false), dropped_parts: 2 });
  expect(view.result.current.view.last_spoken_text).toBe(numeric); view.unmount();
});

test('muted before rendering never claims the proposed numeric words as an actual receipt', async () => {
  audio.muted = true; const view = await start();
  await send(frame([lap({ key: 'position', immediate: false, brief: false, lap_delivery_key: undefined })]));
  expect(audio.play).not.toHaveBeenCalled(); expect(global.fetch.mock.calls.some(([url]) => url.includes('/render'))).toBe(false);
  expect(rows()[0][1]).toBe('muted'); expect(rows()[0][0].rendered_audio).toBeUndefined();
  expect(view.result.current.view).toMatchObject({ last_text: numeric, last_spoken_text: null }); view.unmount();
});

test('muting after preparation retains its real media receipt without reporting a start', async () => {
  const view = await start({ busy: true }); await send(frame([lap()]));
  expect(audio.play).not.toHaveBeenCalled(); audio.muted = true; view.rerender({ busy: false });
  await send(frame([lap()]));
  expect(audio.play).not.toHaveBeenCalled(); expect(rows()).toHaveLength(1);
  expect(rows()[0][0]).toMatchObject({ text: fallback, rendered_audio: receipt() }); expect(rows()[0][1]).toBe('muted');
  expect(view.result.current.view).toMatchObject({ last_text: numeric, last_spoken_text: fallback }); view.unmount();
});

test('retained multipart words and dropped parts stay frozen when the queue is gone', async () => {
  renderResult = preparedResponse({ audio_parts: ['Zmlyc3Q=', 'c2Vjb25k'], audio_timing: timing(2), dropped_parts: 2,
    event: { spoken_text: '남은 첫 문장. 남은 두 문장.', speech_source: 'prepared_sentence', numeric_audio_missing: false, lap_content: 'numeric_plus' } });
  const view = await start(); await send(frame([lap()])); const options = audio.play.mock.calls[0][2];
  await send(frame([])); renderResult.dropped_parts = 0; renderResult.event.spoken_text = numeric;
  act(() => emit(options, 'completed'));
  for (const [row] of rows()) expect(row).toMatchObject({ text: '남은 첫 문장. 남은 두 문장.', dropped_parts: 2,
    rendered_audio: receipt('남은 첫 문장. 남은 두 문장.', 'prepared_sentence', false, 2) }); view.unmount();
});

test.each([false, true])('actual numeric media works with rear-only=%s and keeps measured timing', async rear => {
  renderResult = preparedResponse({ event: { spoken_text: numeric, speech_source: 'prepared_numeric', numeric_audio_missing: false, lap_content: 'numeric_only' } });
  const view = await start(); await send(frame([lap()], { lap_window: { safe: true, traffic: rear ? 'REAR_ONLY' : 'CLEAR' } }));
  expect(audio.play).toHaveBeenCalledTimes(1); const options = audio.play.mock.calls[0][2];
  expect(options.rate).toBe(1.15); expect(options.startDeadline).toBe(Date.now() + 3000);
  expect(rows()[0][0].rendered_audio).toEqual(receipt(numeric, 'prepared_numeric', false));
  await send(frame([])); act(() => emit(options, 'completed'));
  expect(rows()[1][0].rendered_audio).toEqual(rows()[0][0].rendered_audio); view.unmount();
});

test('a numeric candidate with fixed fallback bytes remains blocked in rear-only traffic', async () => {
  const view = await start(); await send(frame([lap()], { lap_window: { safe: true, traffic: 'REAR_ONLY' } }));
  await send(frame([lap()], { lap_window: { safe: true, traffic: 'REAR_ONLY' } }));
  expect(audio.play).not.toHaveBeenCalled(); expect(rows()).toHaveLength(0); view.unmount();
});

test.each([false, true])('receipt capture preserves original/deferred ownership with deferred-first=%s', async deferredFirst => {
  const view = await start();
  const deferred = lap({ id: 'run:deferred', key: 'lap_time_deferred', immediate: false, deferred_lap: true, serial: 2 });
  const first = deferredFirst ? deferred : lap(), second = deferredFirst ? lap() : deferred;
  await send(frame([first])); const options = audio.play.mock.calls[0][2];
  await send(frame([second])); act(() => emit(options, 'interrupted', 'higher_priority'));
  await send(frame([second, first])); expect(audio.play).toHaveBeenCalledTimes(1);
  expect(rows(first.id).map(([row]) => row.rendered_audio)).toEqual([receipt(), receipt()]);
  expect(rows(second.id).some(([, status]) => status === 'started')).toBe(false); view.unmount();
});

test.each([{}, { speech_text: numeric, speech_source: 'prepared_numeric', numeric_audio_missing: false, lap_content: 'numeric_only' }])(
  'legacy mock media without actual spoken metadata does not invent a rendered receipt: %j', async event => {
  renderResult = preparedResponse({ event }); const view = await start(); await send(frame([lap()]));
  expect(audio.play).toHaveBeenCalledTimes(1); expect(rows()[0][0].rendered_audio).toBeUndefined();
  expect(view.result.current.view.last_spoken_text).toBeNull(); view.unmount();
});

test.each([false, true])('cached selected clip chooses exact take words with reviewed=%s', async reviewed => {
  manifest.clips.finish = { reviewed, variants: [
    { audio_base64: 'Zmlyc3Q=', text: '첫 종료 안내입니다.' }, { audio_base64: 'c2Vjb25k', text: '둘째 종료 안내입니다.' },
  ] };
  const view = await start(); const event = lap({ key: 'race_result', audio_key: 'finish', cached: true,
    priority: 2, variant: 1, immediate: false, text: '잠정 5위입니다.', spoken_text: '후보 안내입니다.' });
  await send(frame([event])); const words = reviewed ? '첫 종료 안내입니다.' : '둘째 종료 안내입니다.';
  const options = audio.play.mock.calls[0][2]; await send(frame([])); act(() => emit(options, 'completed'));
  for (const [row] of rows()) expect(row).toMatchObject({ text: words,
    rendered_audio: { spoken_text: words, source: 'client_cached', retained_parts: 1 } });
  expect(view.result.current.view).toMatchObject({ last_text: event.text, last_spoken_text: words }); view.unmount();
});

test('client prepended clip reports the chosen words and combined source', async () => {
  manifest.clips.mandatory_repair = { audio_base64: 'cmVwYWly', text: '필수 수리입니다.' };
  renderResult = preparedResponse({ audio_fallback_key: 'mandatory_repair', audio_parts: ['dGFpbA=='], spoken_text: '남은 안내입니다.',
    event: { spoken_text: '남은 안내입니다.', speech_source: 'prepared_sentence', numeric_audio_missing: false }, dropped_parts: 1 });
  const view = await start(); await send(frame([lap({ key: 'pit_repair', immediate: false, priority: 2 })]));
  const options = audio.play.mock.calls[0][2]; await send(frame([])); act(() => emit(options, 'completed'));
  for (const [row] of rows()) expect(row).toMatchObject({ text: '필수 수리입니다. 남은 안내입니다.', dropped_parts: 1,
    rendered_audio: receipt('필수 수리입니다. 남은 안내입니다.', 'client_combined', false, 2) }); view.unmount();
});

test('a thrown media failure retains its prepared content without claiming a start', async () => {
  audio.play.mockRejectedValueOnce(Error('synthetic media failure'));
  const view = await start(); await send(frame([lap({ key: 'position', immediate: false })]));
  expect(rows()).toHaveLength(1); expect(rows()[0][1]).toBe('failed');
  expect(rows()[0][0]).toMatchObject({ text: fallback, rendered_audio: receipt() });
  expect(view.result.current.view.last_spoken_text).toBe(fallback); view.unmount();
});

test.each(['bad source', 'x'.repeat(65), 17])('receipt bounds omit invalid source %s without inventing optional metadata', async source => {
  renderResult = preparedResponse({ event: { spoken_text: '가'.repeat(2100), speech_source: source, numeric_audio_missing: 'false' } });
  const view = await start(); await send(frame([lap()]));
  expect(rows()[0][0].rendered_audio).toEqual({ spoken_text: '가'.repeat(2000), retained_parts: 1 });
  expect(rows()[0][0].text).toBe('가'.repeat(2000)); view.unmount();
});
