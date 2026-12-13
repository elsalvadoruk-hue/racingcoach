import { act, renderHook } from '@testing-library/react';
import useSpotter from './useSpotter';
import { radioSpeechBudget } from './lib/radioSpeechTiming';

jest.mock('./lib/voiceLibrary', () => ({ ...jest.requireActual('./lib/voiceLibrary'), __esModule: true,
  default: () => ({ revision: 0, trackSelection: action => action() }) }));

const fs = require('fs');
const path = require('path');
const evidenceDir = process.env.FIRST_LAP_EVIDENCE;
const inputDir = process.env.FIRST_LAP_INPUTS || evidenceDir;
const readEvidence = name => {
  const directory = [inputDir, process.env.FIRST_LAP_INITIAL_INPUTS].find(dir => dir && fs.existsSync(path.join(dir, name)));
  return directory ? JSON.parse(fs.readFileSync(path.join(directory, name), 'utf8')) : null;
};
const sourceProof = readEvidence(process.env.FIRST_LAP_BASELINE ? 'baseline-synthetic-live.json' : 'synthetic-live.json');
const recordedProof = readEvidence('recorded-live.json');
const briefProof = readEvidence(process.env.FIRST_LAP_BASELINE ? 'baseline-recorded-brief-live.json' : 'recorded-brief-live.json');
const liveNegatives = readEvidence('live-negatives.json');
const summaries = [];
const clone = value => JSON.parse(JSON.stringify(value));
const originalFetch = global.fetch, originalSocket = global.WebSocket;
let sockets, audio, delivery, requests;
const response = value => ({ ok: true, status: 200, json: async () => value });

beforeEach(() => {
  jest.useFakeTimers(); jest.setSystemTime(1000000); localStorage.clear(); sockets = [];
  delivery = jest.fn(); requests = 0;
  global.WebSocket = jest.fn(() => { const socket = { close: jest.fn() }; sockets.push(socket); return socket; });
  audio = { play: jest.fn(async (_bytes, _mime, options) => { if (!options.valid()) return false;
    options.onStatus('started'); return true; }), setPriorityGate: jest.fn(), cancelPriority: jest.fn(),
    muted: false, volume: 1, spotterRate: 1.15, pitwallRate: 1.15, rate: 1.3 };
});
afterEach(() => { global.fetch = originalFetch; global.WebSocket = originalSocket; jest.restoreAllMocks(); jest.useRealTimers(); });
afterAll(() => {
  if (evidenceDir) fs.writeFileSync(path.join(evidenceDir, `${process.env.FIRST_LAP_JEST_LABEL || 'mounted'}-results.json`), JSON.stringify({
    physicalPlayback: false, scope: 'mounted hook, fake socket/HTTP/media, declared unit controls plus actual source exports',
    results: summaries }, null, 2));
});
const send = async data => act(async () => sockets[0].onmessage({ data: JSON.stringify(data) }));
async function mount(record) {
  const manifest = { voice: 'Fenrir', clips: Object.fromEntries(['test', 'left', 'right'].map(key => [key, { audio_base64: key, text: key }])) };
  global.fetch = jest.fn(async url => {
    if (url.includes('/render')) { requests += 1; return response(record.render); }
    return response(manifest);
  });
  const view = renderHook(() => useSpotter('http://isolated-first-lap', audio, { recordDelivery: delivery }));
  await act(async () => view.result.current.toggle());
  return view;
}

// Declared unit protocol fixture. Source integration below instead uses complete
// learner -> LiveTelemetry -> RaceRadio -> registered render exports unchanged.
function unitRecord() {
  const event = { id: 'unit:1', run_id: 'unit', serial: 1, key: 'lap_time', engineer: 'spotter', priority: 1,
    text: '1랩, 1분 48.70초입니다.', speech_text: '1분 48초 7입니다.', cached: false, immediate: true,
    lap_delivery_key: 'unit:lap:1', lap_content: 'numeric_only', expires_in_ms: 2000 };
  const frame = { type: 'spotter', active: true, occupied: false, raw_state: 1, state: 1, events: [], run_id: 'unit',
    sent_at: 1000.1, radio: { connected: true, run_id: 'unit', events: [event], quiet: true, brief_quiet: true,
      session_time: 100.1, lap_number: 2, distance_pct: .001, speech_learned_laps: 1,
      workload_in_s: null, lap_workload_in_s: 6, speech_hold_s: 1, source_age_s: 0,
      lap_window: { safe: true, single_lap: true, traffic: 'CLEAR', basis: 'measured_numeric_brief',
        strict_safe: false, preparable: true } } };
  const previous = clone(frame); previous.radio.events = []; previous.radio.session_time = 100.;
  previous.radio.distance_pct = 0.; previous.sent_at = 1000.;
  const render = { event: { ...event, spoken_text: event.speech_text, speech_source: 'prepared_numeric',
    numeric_audio_missing: false, lap_content: 'numeric_only' }, audio_base64: 'selected-unit-bytes',
    audio_parts: ['selected-unit-bytes'], audio_timing: { version: 1, basis: 'selected_audio_bytes',
      duration_s: .4, part_seconds: [.4], part_sha256: ['a'.repeat(64)] } };
  return { frame, preceding_frame: previous, render };
}
async function approach(record) {
  const previous = clone(record.preceding_frame); previous.radio.events = [];
  jest.setSystemTime(Math.ceil(previous.sent_at * 1000) + 1);
  await send(previous);
  const receiptAt = Number.isFinite(record.frame.sent_at) ? Math.ceil(record.frame.sent_at * 1000) + 1 : Date.now() + 100;
  act(() => jest.advanceTimersByTime(Math.max(0, receiptAt - Date.now())));
  await send(record.frame);
}

(sourceProof ? test : test.skip).each(['one_lap', 'two_laps'])('real learner %s reaches exactly one selected media start', async name => {
  const record = sourceProof.records[name], view = await mount(record);
  await approach(record);
  summaries.push({ name, learned: record.frame.radio.speech_learned_laps,
    general: record.frame.radio.workload_in_s, lapBudget: record.frame.radio.lap_workload_in_s,
    selectedAudioSeconds: record.render.audio_timing.duration_s,
    renderRequests: requests, mediaStarts: audio.play.mock.calls.length });
  expect(requests).toBe(1); expect(audio.play).toHaveBeenCalledTimes(1);
  const options = audio.play.mock.calls[0][2];
  expect(options.valid()).toBe(true);
  expect(audio.play.mock.calls[0][0]).toEqual(record.render.audio_parts);
  const required = radioSpeechBudget(record.frame.radio.events[0], { audio: record.render.audio_parts,
    audioTiming: record.render.audio_timing }, audio);
  const budget = Object.hasOwn(record.frame.radio, 'lap_workload_in_s')
    ? record.frame.radio.lap_workload_in_s : record.frame.radio.workload_in_s;
  expect(budget).toBeGreaterThan(required + 1);
  const started = delivery.mock.calls.find(([, status]) => status === 'started')[0];
  expect(started.waiting.window.available_s).toBe(budget);
  expect(started.rendered_audio).toEqual({ spoken_text: record.render.event.spoken_text,
    source: 'prepared_numeric', numeric_audio_missing: false, retained_parts: 1 });
  await send(record.frame);
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

// Explicit role validation is part of claimed numeric identity, including the
// strict learned policy. These role/identity variants are declared unit wire
// controls; the recorded/API schedules above retain their original spotter.
const engineerControls = [
  ['missing', undefined], ['empty', ''], ['whitespace', '   '], ['padded role', ' spotter '],
  ['unknown role', 'engineer'], ['wrong case', 'Spotter'], ['null', null], ['boolean', false],
  ['number', 1], ['array', ['spotter']], ['object', { role: 'spotter' }],
];
const engineerBases = ['measured', 'strict-learned'];
function engineerRecord(basis) {
  const record = unitRecord();
  if (basis === 'strict-learned') {
    record.frame.radio.lap_window.basis = 'strict_legacy';
    record.frame.radio.lap_window.single_lap = false; record.frame.radio.speech_learned_laps = 2;
  }
  return record;
}
function setEngineer(event, value) {
  if (value === undefined) delete event.engineer;
  else event.engineer = value;
}

test.each(engineerBases.flatMap(basis => engineerControls.map(([name, value]) => [basis, name, value])))(
  '%s rejects matching invalid candidate and response engineer: %s', async (basis, _name, value) => {
    const record = engineerRecord(basis);
    setEngineer(record.frame.radio.events[0], value); setEngineer(record.render.event, value);
    const view = await mount(record); await approach(record);
    const state = { current: clone(record.frame) };
    await nextNumeric(state); await nextNumeric(state);
    expect(requests).toBe(0); expect(audio.play).not.toHaveBeenCalled(); view.unmount();
  });

test.each(engineerBases.flatMap(basis => engineerControls.map(([name, value]) => [basis, name, value])))(
  '%s rejects invalid response-only engineer before cache publication: %s', async (basis, _name, value) => {
    const state = await pendingNumeric(engineerRecord(basis), basis === 'measured');
    const body = clone(state.record.render); setEngineer(body.event, value);
    await nextNumeric(state, f => { f.occupied = true; }); await finishNumeric(state, 0, body);
    expect(audio.play).not.toHaveBeenCalled();
    for (let i = 0; i < 6; i += 1) await nextNumeric(state, () => {}, 100);
    expect(requests).toBe(2); expect(audio.play).not.toHaveBeenCalled(); state.view.unmount();
  });

test.each(engineerBases.flatMap(basis => ['spotter', 'coach', 'race', 'strategy'].map(role => [basis, role])))(
  '%s preserves supported explicit numerical role %s', async (basis, role) => {
    const record = engineerRecord(basis);
    record.frame.radio.events[0].engineer = role; record.render.event.engineer = role;
    const view = await mount(record); await approach(record);
    expect(requests).toBe(1); expect(audio.play).toHaveBeenCalledTimes(1);
    expect(audio.play.mock.calls[0][2]).toMatchObject({ channel: role === 'spotter' ? 'spotter' : 'pitwall', rate: 1.15 });
    expect(delivery.mock.calls.find(([, status]) => status === 'started')[0].engineer).toBe(role); view.unmount();
  });

test.each(engineerBases.flatMap(basis => ['id', 'run_id', 'lap_delivery_key', 'speech_text', 'immediate'].map(field => [basis, field])))(
  '%s marked numeric candidate missing %s cannot borrow legacy ordinary eligibility', async (basis, field) => {
    const record = engineerRecord(basis); delete record.frame.radio.events[0][field];
    const view = await mount(record); await approach(record);
    expect(requests).toBe(0); expect(audio.play).not.toHaveBeenCalled(); view.unmount();
  });

test.each(engineerBases)('%s invalid canonical role evicts an already retained response', async basis => {
  const state = await pendingNumeric(engineerRecord(basis), basis === 'measured');
  await nextNumeric(state, f => { f.occupied = true; }); await finishNumeric(state);
  expect(audio.play).not.toHaveBeenCalled();
  await nextNumeric(state, f => { delete f.radio.events[0].engineer; });
  expect(requests).toBe(1); expect(audio.play).not.toHaveBeenCalled();
  await nextNumeric(state, f => { f.radio.events[0].engineer = 'spotter'; });
  expect(requests).toBe(2); expect(audio.play).not.toHaveBeenCalled(); state.view.unmount();
});

test('bounded measured numerical clip starts on a fresh source pair', async () => {
  const record = unitRecord(), view = await mount(record);
  await approach(record);
  expect(requests).toBe(1); expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

(liveNegatives && sourceProof ? test : test.skip).each(liveNegatives ? Object.keys(liveNegatives) : ['unavailable'])(
  'actual learner/live negative %s preserves playback guards during preparation', async name => {
    const record = clone(sourceProof.records.one_lap), frame = clone(liveNegatives[name].frame);
    // Explicit negative event fixture keeps a candidate present to test the
    // measured safety gate; it does not invent road estimates or learner laps.
    frame.radio.events = record.frame.radio.events.map(e => ({ ...e, run_id: frame.radio.run_id,
      id: `${frame.radio.run_id}:negative`, lap_delivery_key: `${frame.radio.run_id}:negative-lap` }));
    const view = await mount(record); jest.setSystemTime(Math.ceil(frame.sent_at * 1000) + 1); await send(frame);
    expect(requests).toBe(frame.radio.lap_window.preparable ? 1 : 0); expect(audio.play).not.toHaveBeenCalled();
    summaries.push({ name: `source_negative_${name}`, learned: frame.radio.speech_learned_laps,
      lapBudget: frame.radio.lap_workload_in_s, lapWindow: frame.radio.lap_window,
      historySeeded: false, requests, mediaStarts: 0 });
    view.unmount();
  });

test.each([
  ['null budget', r => { r.frame.radio.lap_workload_in_s = null; }],
  ['negative budget', r => { r.frame.radio.lap_workload_in_s = -1; }],
  ['unknown source age', r => { r.frame.radio.source_age_s = null; }],
  ['absent source age', r => { delete r.frame.radio.source_age_s; }],
  ['negative source age', r => { r.frame.radio.source_age_s = -.01; }],
  ['stale source', r => { r.frame.radio.source_age_s = .5; }],
  ['unknown hold', r => { r.frame.radio.speech_hold_s = null; }],
  ['unknown transport', r => { delete r.frame.sent_at; }],
  ['current source gap', r => { r.frame.radio.session_time += 2; }],
  ['held source', r => { r.frame.radio.session_time = r.preceding_frame.radio.session_time; }],
  ['backwards progress', r => { r.frame.radio.distance_pct = -.001; }],
  ['string progress', r => { r.frame.radio.distance_pct = '.001'; }],
  ['negative transport clock', r => { r.frame.sent_at = null; }],
  ['unknown timing', r => { delete r.render.audio_timing; }],
  ['wrong timing basis', r => { r.render.audio_timing.basis = 'estimate'; }],
  ['zero audio', r => { r.render.audio_timing.duration_s = 0; r.render.audio_timing.part_seconds = [0]; }],
  ['incomplete timing', r => { r.render.audio_timing.duration_s = .5; }],
  ['audio too long', r => { r.render.audio_timing.duration_s = 10; r.render.audio_timing.part_seconds = [10]; }],
  ['multipart', r => { r.render.audio_parts.push('second'); r.render.audio_timing.duration_s = .8;
    r.render.audio_timing.part_seconds = [.4, .4]; r.render.audio_timing.part_sha256.push('b'.repeat(64)); }],
  ['missing numeric', r => { r.render.event.numeric_audio_missing = true; }],
  ['unknown numeric', r => { delete r.render.event.numeric_audio_missing; }],
  ['wrong selected content', r => { r.render.event.lap_content = 'nonnumeric'; }],
  ['wrong candidate content', r => { r.frame.radio.events[0].lap_content = 'mixed'; }],
  ['no spoken number', r => { r.render.event.spoken_text = '기록 갱신입니다.'; }],
  ['truncated spoken number', r => { r.render.event.spoken_text = '1분 48초입니다.'; }],
  ['wrong spoken number', r => { r.render.event.spoken_text = '1분 49초 7입니다.'; }],
  ['unknown traffic', r => { r.frame.radio.lap_window.traffic = 'UNKNOWN'; }],
  ['close traffic', r => { r.frame.radio.lap_window.traffic = 'BLOCKED'; }],
  ['strict safety hold', r => { r.frame.radio.lap_window.safe = false; }],
  ['occupied', r => { r.frame.occupied = true; }],
  ['disconnected', r => { r.frame.radio.connected = false; }],
])('first-lap %s prevents a media start', async (name, change) => {
  const record = unitRecord(); change(record);
  const view = await mount(record); await approach(record);
  expect(audio.play).not.toHaveBeenCalled();
  summaries.push({ name, unitControl: true, requests, mediaStarts: 0 });
  view.unmount();
});

test.each([[1, 1, false], [1.4, 1, true], [1.4, 2, false], [1.4, -1, true]])(
  'selected rate %s and hold %s share the measured budget', async (rate, hold, expected) => {
    const record = unitRecord(); audio.spotterRate = rate;
    record.frame.radio.lap_workload_in_s = 3.; record.frame.radio.speech_hold_s = hold;
    record.render.audio_timing.duration_s = 2.; record.render.audio_timing.part_seconds = [2.];
    const view = await mount(record); await approach(record);
    expect(audio.play).toHaveBeenCalledTimes(expected ? 1 : 0);
    expect(audio.play.mock.calls.map(call => call[2].rate)).toEqual(expected ? [rate] : []);
    view.unmount();
  });

test.each([[true, 1], [false, 0]])('legacy field absent=%s has only the absent fallback', async (absent, expected) => {
  const record = unitRecord(); record.frame.radio.workload_in_s = 8;
  record.frame.radio.lap_window.single_lap = false;
  record.frame.radio.lap_window.basis = 'strict_legacy';
  if (absent) delete record.frame.radio.lap_workload_in_s;
  else record.frame.radio.lap_workload_in_s = null;
  const view = await mount(record); await approach(record);
  expect(audio.play).toHaveBeenCalledTimes(expected); view.unmount();
});

test('source plus measured transport age is debited before the complete audio and hold', async () => {
  const record = unitRecord(); record.frame.radio.lap_workload_in_s = 2.; record.frame.radio.source_age_s = .2;
  const view = await mount(record);
  const before = clone(record.preceding_frame); await send(before);
  act(() => jest.advanceTimersByTime(300)); await send(record.frame);
  expect(requests).toBe(1); expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

test('constant transport delay is debited even when the relative frame-lag baseline absorbs it', async () => {
  const record = unitRecord(); record.frame.radio.lap_workload_in_s = 2.;
  record.preceding_frame.sent_at -= .3; record.frame.sent_at -= .3;
  const view = await mount(record);
  await send(record.preceding_frame);
  act(() => jest.advanceTimersByTime(100)); await send(record.frame);
  expect(requests).toBe(1); expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

test('receipt age and the 600ms frame gate cannot be reset by a held source frame', async () => {
  const record = unitRecord(); let finishResponse;
  const view = await mount(record);
  const baseFetch = global.fetch;
  global.fetch = jest.fn(url => url.includes('/render') ? new Promise(resolve => { finishResponse = resolve; }) : baseFetch(url));
  await approach(record);
  act(() => jest.advanceTimersByTime(601)); await send(record.frame);
  await act(async () => { finishResponse(response(record.render)); });
  expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

test('deferred ownership and newer lap never replay an already started numerical lap', async () => {
  const record = unitRecord(), view = await mount(record); await approach(record);
  expect(audio.play).toHaveBeenCalledTimes(1);
  const later = clone(record.frame); later.radio.events[0] = { ...later.radio.events[0],
    id: 'unit:deferred', immediate: false, deferred_lap: true, expires_in_ms: 25000 };
  await send(later); expect(audio.play).toHaveBeenCalledTimes(1);
  later.radio.events = []; later.radio.lap_number = 3; later.radio.session_time += 108;
  await send(later); expect(audio.play).toHaveBeenCalledTimes(1); view.unmount();
});

test('a cold deferred numerical lap starts only once and preserves safety options', async () => {
  const record = unitRecord(); Object.assign(record.frame.radio.events[0], {
    id: 'unit:deferred', key: 'lap_time_deferred', immediate: false, deferred_lap: true, expires_in_ms: 25000 });
  Object.assign(record.render.event, { id: 'unit:deferred', key: 'lap_time_deferred', immediate: false, deferred_lap: true });
  const view = await mount(record); await approach(record);
  expect(audio.play).toHaveBeenCalledTimes(1);
  expect(audio.play.mock.calls[0][2]).toMatchObject({ priority: 1, interrupt: false, rate: 1.15 });
  await send(record.frame); expect(audio.play).toHaveBeenCalledTimes(1); view.unmount();
});

test.each(['lap_time', 'personal_best', 'lap_time_deferred', 'personal_best_deferred'])(
  'measured brief budget is exclusive to CLEAR complete numeric %s, including later laps', async key => {
    const record = unitRecord(); record.frame.radio.events[0].key = key;
    record.render.event.key = key;
    record.frame.radio.workload_in_s = 0; record.frame.radio.corner_in_s = 0;
    record.frame.radio.speech_learned_laps = 2; record.frame.radio.lap_window.single_lap = false;
    const view = await mount(record); await approach(record);
    expect(audio.play).toHaveBeenCalledTimes(1); view.unmount();
  });

test.each(['REAR_ONLY', 'UNKNOWN', 'BLOCKED'])('brief history cannot authorize %s traffic', async traffic => {
  const record = unitRecord(); record.frame.radio.lap_window.traffic = traffic;
  record.frame.radio.workload_in_s = 0; record.frame.radio.lap_window.strict_safe = false;
  const view = await mount(record); await approach(record);
  expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

test('a non-lap key cannot borrow numerical brief permission', async () => {
  const record = unitRecord(); record.frame.radio.events[0].key = 'other_immediate';
  const view = await mount(record); await approach(record);
  expect(requests).toBe(0); expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

async function recordedPlayback(phase, latency, options = {}) {
  const record = briefProof.records[String(phase)];
  const view = await mount({ render: {} });
  let sourceTime = record.frames[0].radio.session_time;
  const requestRows = [], startTimes = [];
  const baseFetch = global.fetch, basePlay = audio.play.getMockImplementation();
  global.fetch = jest.fn((url, init) => {
    if (!url.includes('/render')) return baseFetch(url, init);
    const identifier = decodeURIComponent(url.match(/radio\/([^/]+)\/render/)[1]);
    const body = record.renders[identifier];
    if (!body) throw new Error(`Missing real registered response for ${identifier}`);
    const delay = Array.isArray(latency) ? latency[requestRows.length % latency.length] : latency;
    requests += 1;
    const row = { url, event: identifier, sourceAtRequest: sourceTime, delay, aborted: false };
    requestRows.push(row); init?.signal?.addEventListener('abort', () => { row.aborted = true; });
    return new Promise(resolve => setTimeout(() => { row.sourceAtReady = sourceTime; resolve(response(body)); }, delay));
  });
  audio.play.mockImplementation(async (...args) => { const valid = args[2].valid();
    if (valid) startTimes.push(sourceTime); return basePlay(...args); });
  jest.setSystemTime(Math.ceil(record.frames[0].sent_at * 1000) + 1);
  for (const original of record.frames) {
    const frame = clone(original); sourceTime = frame.radio.session_time;
    options.changeFrame?.(frame);
    const target = Math.ceil(original.sent_at * 1000) + 1;
    const elapsedMs = target - Date.now();
    if (elapsedMs > 0) await act(async () => { jest.advanceTimersByTime(elapsedMs); });
    await send(frame);
  }
  summaries.push({ name: options.name || `recorded_phase${phase}_${JSON.stringify(latency)}ms`,
    phase, requests, startTimes, requestRows, selectedDuration: 1.94,
    physicalPlayback: false, declaredSafety: record.declared_fixtures });
  return { record, view, requests: requestRows, startTimes };
}

(briefProof ? test : test.skip).each([[0, 250], [0, 1000], [1, 250], [1, 1000]])(
  'recorded actual first lap phase%s is prepared %sms early and starts once before expiry', async (phase, latency) => {
    const result = await recordedPlayback(phase, latency);
    const expected = process.env.FIRST_LAP_BASELINE ? 0 : 1;
    expect(result.startTimes).toHaveLength(expected);
    expect(result.startTimes.every(at => at < 354.25)).toBe(true);
    expect(result.startTimes.every(at => Math.abs(at - (phase === 0 ? 348.95 : 348.9333333333)) < .04)).toBe(true);
    const ready = result.requests.filter(row => row.url.endsWith('?prepared=1') && row.sourceAtReady < 348.9 && !row.aborted);
    expect(ready.length > 0).toBe(expected === 1);
    expect(result.requests).toHaveLength(expected ? 2 : 0);
    expect(audio.play.mock.calls.every(call => result.record.renders[Object.keys(result.record.renders)[1]].audio_parts[0] === call[0][0])).toBe(true);
    result.view.unmount();
  });

(briefProof ? test : test.skip).each([[0, [250, 700]], [1, [1900, 1000]]])(
  'recorded phase%s variable latency preserves event cancellation and the deferred start', async (phase, latency) => {
    const result = await recordedPlayback(phase, latency);
    expect(result.startTimes).toHaveLength(1); expect(result.startTimes[0]).toBeLessThan(354.25);
    result.view.unmount();
  });

(briefProof ? test : test.skip).each([
  ['unknown', frame => { frame.radio.lap_window.traffic = 'UNKNOWN'; frame.radio.lap_window.preparable = false; }],
  ['blocked', frame => { frame.radio.lap_window.traffic = 'BLOCKED'; frame.radio.lap_window.preparable = false; }],
  ['rear_only_strict', frame => { frame.radio.lap_window.traffic = 'REAR_ONLY'; frame.radio.lap_window.preparable = false; }],
  ['current_brake_or_steer', frame => { frame.radio.lap_window.safe = false; }],
  ['flags_pit_replay', frame => { frame.radio.lap_window.safe = false; frame.radio.lap_window.preparable = false; }],
  ['stale_source', frame => { frame.radio.source_age_s = .6; }],
  ['unknown_source', frame => { frame.radio.source_age_s = null; }],
  ['stale_receipt', frame => { frame.sent_at -= .6; }],
  ['expired', frame => { frame.radio.events = frame.radio.events.filter(e => e.immediate); }],
])('recorded negative %s never starts numerical media', async (name, changeFrame) => {
  const result = await recordedPlayback(0, 250, { name, changeFrame });
  expect(result.startTimes).toHaveLength(0); result.view.unmount();
});

(briefProof ? test : test.skip)('pending preparation past the real window never creates fallback media', async () => {
  const result = await recordedPlayback(0, 26000, { name: 'pending_misses_window' });
  expect(result.startTimes).toHaveLength(0);
  expect(result.requests.every(row => row.url.endsWith('?prepared=1'))).toBe(true); result.view.unmount();
});

test('selection generation cancels an early numerical preparation before any playback', async () => {
  const record = unitRecord(); record.frame.radio.lap_window.safe = false;
  const view = await mount(record); let finishAudio, finishSelection, selection;
  const normal = global.fetch; let renderSignal;
  global.fetch = jest.fn((url, init) => {
    if (url.includes('/render')) { renderSignal = init.signal;
      return new Promise(resolve => { finishAudio = resolve; }); }
    if (url.endsWith('/prepare')) return new Promise(resolve => { finishSelection = resolve; });
    return normal(url, init);
  });
  await approach(record);
  expect(finishAudio).toBeDefined(); expect(audio.play).not.toHaveBeenCalled();
  act(() => { selection = view.result.current.changeSettings({ voice: 'Aoede' }); });
  await act(async () => { await Promise.resolve(); });
  expect(renderSignal.aborted).toBe(true);
  await act(async () => { finishAudio(response(record.render)); });
  expect(finishSelection).toBeDefined();
  await act(async () => { finishSelection(response({ voice: 'Aoede', clips: Object.fromEntries(
    ['test', 'left', 'right'].map(key => [key, { audio_base64: key, text: key }])) })); await selection; });
  expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

(recordedProof ? test : test.skip).each(['strict', 'declared_clear', 'unknown_traffic', 'close_traffic'])(
  'original recorded mechanical input %s remains within measured road and declared safety', async name => {
    const record = recordedProof.records[name];
    const view = await mount(record);
    jest.setSystemTime(Math.ceil(record.frames[0].sent_at * 1000) + 1);
    for (const frame of record.frames) {
      const wait = Math.ceil(frame.sent_at * 1000) + 1 - Date.now();
      if (wait > 0) act(() => jest.advanceTimersByTime(wait));
      await send(frame);
    }
    expect(requests).toBe(record.expectedRenderRequests);
    expect(audio.play).toHaveBeenCalledTimes(record.expectedMediaStarts);
    summaries.push({ name: `recorded_${name}`, originalChannels: recordedProof.original_channels,
      injected: record.injected, frames: record.frames.length, requests, mediaStarts: audio.play.mock.calls.length,
      authoritativeTraffic: false, physicalPlayback: false });
    view.unmount();
  });

// Declared protocol controls isolate response ownership from live start safety.
// Recorded mechanical positives above and captured registered responses below
// do not use these generated budgets or short unit audio.
async function pendingNumeric(record = unitRecord(), preparingOnly = true) {
  if (preparingOnly) record.frame.radio.lap_window.safe = false;
  const view = await mount(record), pending = [];
  const normal = global.fetch;
  global.fetch = jest.fn((url, init) => {
    if (!url.includes('/render')) return normal(url, init);
    requests += 1;
    return new Promise(resolve => pending.push({ init, resolve: body => resolve(response(body)) }));
  });
  await approach(record);
  expect(pending).toHaveLength(1);
  return { record, view, pending, current: clone(record.frame) };
}
async function nextNumeric(state, change = () => {}, elapsed = 50) {
  const frame = clone(state.current);
  frame.radio.session_time += elapsed / 1000;
  frame.radio.distance_pct += .001;
  frame.radio.lap_window.safe = true;
  frame.radio.lap_window.preparable = true;
  frame.radio.source_age_s = 0; frame.occupied = false;
  await act(async () => { jest.advanceTimersByTime(elapsed); });
  frame.sent_at = Date.now() / 1000;
  change(frame); state.current = frame; await send(frame);
}
async function finishNumeric(state, index = 0, body = state.record.render) {
  await act(async () => state.pending[index].resolve(body));
}

test.each([
  ['overlap', f => { f.occupied = true; }],
  ['workload', f => { f.radio.lap_window.safe = false; }],
  ['preparation hold', f => { f.radio.lap_window.safe = false; f.radio.lap_window.preparable = false; }],
  ['stale source', f => { f.radio.source_age_s = .5; }],
  ['unknown source', f => { f.radio.source_age_s = null; }],
  ['future whole quantum', f => { f.sent_at += .002; }],
  ['unknown transport', f => { delete f.sent_at; }],
  ['stale transport', f => { f.sent_at -= .499; }],
  ['current source gap', f => { f.radio.session_time += 2; }],
])('ready numeric response survives %s without starting or refetching', async (name, change) => {
  const state = await pendingNumeric(); await nextNumeric(state, change); await finishNumeric(state);
  expect(audio.play).not.toHaveBeenCalled(); expect(requests).toBe(1);
  await nextNumeric(state);
  expect(requests).toBe(1); expect(audio.play).toHaveBeenCalledTimes(1);
  expect(audio.play.mock.calls[0][0]).toEqual(state.record.render.audio_parts);
  await nextNumeric(state); expect(audio.play).toHaveBeenCalledTimes(1);
  summaries.push({ name: `retention_${name}`, unitControl: true, requests, mediaStarts: 1 });
  state.view.unmount();
});

test('complete numerical identity in the existing strict learned path retains across overlap too', async () => {
  const record = unitRecord();
  record.frame.radio.lap_window.basis = 'strict_legacy'; record.frame.radio.lap_window.single_lap = false;
  record.frame.radio.speech_learned_laps = 2;
  const state = await pendingNumeric(record, false);
  await nextNumeric(state, f => { f.occupied = true; }); await finishNumeric(state);
  expect(audio.play).not.toHaveBeenCalled(); expect(requests).toBe(1);
  await nextNumeric(state); expect(requests).toBe(1); expect(audio.play).toHaveBeenCalledTimes(1); state.view.unmount();
});

test.each([
  ['token', f => { f.radio.events[0].lap_delivery_key += ':replacement'; }],
  ['number', f => { f.radio.events[0].speech_text = '1분 49초 7입니다.'; }],
  ['key', f => { f.radio.events[0].key = 'personal_best'; }],
])('canonical %s replacement refuses an outstanding old numeric response', async (name, change) => {
  const state = await pendingNumeric();
  await nextNumeric(state, f => { change(f); f.radio.lap_window.safe = false; });
  await finishNumeric(state); expect(audio.play).not.toHaveBeenCalled();
  await nextNumeric(state); expect(requests).toBe(2); expect(audio.play).not.toHaveBeenCalled();
  state.view.unmount();
});

test('semantic replacement also evicts an already retained numeric response', async () => {
  const state = await pendingNumeric(); await finishNumeric(state);
  await nextNumeric(state, f => { f.radio.events[0].speech_text = '1분 49초 7입니다.'; });
  expect(requests).toBe(2); expect(audio.play).not.toHaveBeenCalled(); state.view.unmount();
});

test('the canonical shorter deadline refuses an otherwise live captured request', async () => {
  const state = await pendingNumeric();
  await nextNumeric(state, f => { f.radio.events[0].expires_in_ms = 1; f.radio.lap_window.safe = false; });
  await act(async () => { jest.advanceTimersByTime(2); }); await finishNumeric(state);
  await nextNumeric(state); expect(requests).toBe(1); expect(audio.play).not.toHaveBeenCalled(); state.view.unmount();
});

test('a longer later wire TTL cannot revive the captured request deadline', async () => {
  const record = unitRecord(); record.frame.radio.events[0].expires_in_ms = 300;
  const state = await pendingNumeric(record);
  await nextNumeric(state, f => { f.radio.events[0].expires_in_ms = 25000; f.radio.lap_window.safe = false; });
  for (let i = 0; i < 6; i += 1) await nextNumeric(state, f => { f.radio.lap_window.safe = false; });
  expect(state.pending[0].init.signal.aborted).toBe(true);
  await finishNumeric(state); expect(requests).toBe(1); expect(audio.play).not.toHaveBeenCalled(); state.view.unmount();
});

test.each(['stop', 'unmount', 'standby', 'run', 'eviction', 'voice', 'alerts'])(
  '%s before response cannot publish or start old selected numeric media', async action => {
    const state = await pendingNumeric();
    if (action === 'stop') await act(async () => state.view.result.current.toggle());
    if (action === 'unmount') state.view.unmount();
    if (action === 'standby') { audio.standby = true; state.view.rerender(); }
    if (action === 'run') await nextNumeric(state, f => { f.run_id = 'new-run'; f.radio.run_id = 'new-run'; f.radio.events = []; });
    if (action === 'eviction') await nextNumeric(state, f => { f.radio.events = []; });
    if (action === 'voice') await act(async () => state.view.result.current.changeSettings({ voice: 'Aoede' }));
    if (action === 'alerts') await act(async () => state.view.result.current.changeSettings({ alerts: { ...state.view.result.current.settings.alerts, lap_time: false } }));
    await finishNumeric(state); expect(audio.play).not.toHaveBeenCalled();
    if (action !== 'unmount') state.view.unmount();
  });

test('an original sibling start rejects a concurrently completing deferred response', async () => {
  const state = await pendingNumeric();
  const deferred = { ...state.current.radio.events[0], id: 'unit:2', key: 'lap_time_deferred',
    immediate: false, deferred_lap: true, expires_in_ms: 25000 };
  await nextNumeric(state, f => { f.radio.events.push(deferred); f.radio.lap_window.safe = false; });
  expect(state.pending).toHaveLength(2);
  await finishNumeric(state);
  await nextNumeric(state); expect(audio.play).toHaveBeenCalledTimes(1);
  const deferredBody = clone(state.record.render); Object.assign(deferredBody.event, deferred);
  await finishNumeric(state, 1, deferredBody); await nextNumeric(state);
  expect(audio.play).toHaveBeenCalledTimes(1); expect(requests).toBe(2); state.view.unmount();
});

test.each([
  ['wrong event', b => { b.event.id = 'other'; }],
  ['wrong key', b => { b.event.key = 'personal_best'; }],
  ['wrong run', b => { b.event.run_id = 'other'; }],
  ['wrong token', b => { b.event.lap_delivery_key = 'other'; }],
  ['wrong number', b => { b.event.spoken_text = '1분 49초 7입니다.'; }],
  ['nonnumeric', b => { b.event.spoken_text = '기록 갱신입니다.'; }],
  ['custom source', b => { b.event.speech_source = 'custom_pack'; }],
  ['fixed fallback', b => { b.audio_fallback_key = 'optional_repair'; }],
  ['missing numeric', b => { b.event.numeric_audio_missing = true; }],
  ['unknown numeric', b => { delete b.event.numeric_audio_missing; }],
  ['wrong content', b => { b.event.lap_content = 'report'; }],
  ['no timing', b => { delete b.audio_timing; }],
  ['zero timing', b => { b.audio_timing.duration_s = 0; b.audio_timing.part_seconds = [0]; }],
  ['incomplete timing', b => { b.audio_timing.duration_s = .8; }],
  ['multipart', b => { b.audio_parts.push('other'); b.audio_timing.duration_s = .8;
    b.audio_timing.part_seconds.push(.4); b.audio_timing.part_sha256.push('b'.repeat(64)); }],
])('invalid ready %s never publishes numeric success', async (_name, change) => {
  const state = await pendingNumeric(), bad = clone(state.record.render); change(bad);
  await finishNumeric(state, 0, bad); await nextNumeric(state);
  for (let i = 0; i < 6; i += 1) await nextNumeric(state, () => {}, 100);
  expect(requests).toBe(2); expect(audio.play).not.toHaveBeenCalled(); state.view.unmount();
});

test.each(['lap_delivery_key', 'speech_text'])('missing candidate %s never requests numeric preparation', async field => {
  const record = unitRecord(); delete record.frame.radio.events[0][field];
  const view = await mount(record); await approach(record);
  expect(requests).toBe(0); expect(audio.play).not.toHaveBeenCalled(); view.unmount();
});

test('two completed sibling responses still yield exactly one lap start', async () => {
  const state = await pendingNumeric();
  const deferred = { ...state.current.radio.events[0], id: 'unit:2', key: 'lap_time_deferred',
    immediate: false, deferred_lap: true, expires_in_ms: 25000 };
  await nextNumeric(state, f => { f.radio.events.push(deferred); f.radio.lap_window.safe = false; });
  const body = clone(state.record.render);
  Object.assign(body.event, { id: deferred.id, key: deferred.key, immediate: false, deferred_lap: true });
  await finishNumeric(state); await finishNumeric(state, 1, body);
  expect(audio.play).not.toHaveBeenCalled(); await nextNumeric(state);
  expect(audio.play).toHaveBeenCalledTimes(1); await nextNumeric(state);
  expect(requests).toBe(2); expect(audio.play).toHaveBeenCalledTimes(1); state.view.unmount();
});

test.each([[1, 1], [1.15, 1], [1.4, 1], [1.4, 3]])(
  'retained bytes recheck selected rate%s and hold%s at start', async (rate, hold) => {
    const state = await pendingNumeric(); await finishNumeric(state);
    audio.spotterRate = rate;
    await nextNumeric(state, f => { f.radio.lap_workload_in_s = 3; f.radio.speech_hold_s = hold; });
    expect(audio.play).toHaveBeenCalledTimes(hold === 3 ? 0 : 1); expect(requests).toBe(1);
    if (hold === 3) await nextNumeric(state, f => { f.radio.speech_hold_s = 0; });
    expect(audio.play).toHaveBeenCalledTimes(1); expect(audio.play.mock.calls[0][2].rate).toBe(rate); state.view.unmount();
  });

test.each([.498, .499])('retained response debits source-age%s plus one-ms upper transport', async sourceAge => {
  const state = await pendingNumeric(); await finishNumeric(state);
  await nextNumeric(state, f => { f.radio.source_age_s = sourceAge; });
  expect(audio.play).toHaveBeenCalledTimes(sourceAge === .498 ? 1 : 0);
  if (sourceAge === .499) await nextNumeric(state);
  expect(requests).toBe(1); expect(audio.play).toHaveBeenCalledTimes(1); state.view.unmount();
});

test.each(['pending', 'busy', 'http error', 'network error', 'pending with audio', 'unexpected 201'])(
  'permanent %s retains the existing three-request bound and backoff', async mode => {
    const record = unitRecord(); Object.assign(record.frame.radio.events[0], { key: 'lap_time_deferred',
      immediate: false, deferred_lap: true, expires_in_ms: 25000 });
    Object.assign(record.render.event, { key: 'lap_time_deferred', immediate: false, deferred_lap: true });
    const view = await mount(record), normal = global.fetch;
    global.fetch = jest.fn(url => {
      if (!url.includes('/render')) return normal(url);
      requests += 1;
      if (mode === 'network error') return Promise.reject(new Error('isolated offline error'));
      if (mode === 'http error') return Promise.resolve({ ok: false, status: 500, json: async () => ({ detail: 'offline' }) });
      if (mode === 'pending with audio') return Promise.resolve(response({ ...record.render, pending: true }));
      if (mode === 'unexpected 201') return Promise.resolve({ ...response(record.render), status: 201 });
      return Promise.resolve(response({ [mode]: true }));
    });
    await approach(record);
    const state = { current: clone(record.frame) };
    for (let i = 0; i < 50; i += 1) await nextNumeric(state, () => {}, 100);
    expect(requests).toBe(3); expect(audio.play).not.toHaveBeenCalled(); view.unmount();
  });

test('a selected response after the real request timeout cannot resurrect its old flight', async () => {
  const record = unitRecord(); Object.assign(record.frame.radio.events[0], { key: 'lap_time_deferred',
    immediate: false, deferred_lap: true, expires_in_ms: 25000 });
  Object.assign(record.render.event, { key: 'lap_time_deferred', immediate: false, deferred_lap: true });
  const state = await pendingNumeric(record);
  for (let i = 0; i < 81; i += 1) await nextNumeric(state, f => { f.radio.lap_window.safe = false; }, 100);
  expect(state.pending[0].init.signal.aborted).toBe(true);
  await finishNumeric(state); expect(audio.play).not.toHaveBeenCalled();
  for (let i = 0; i < 6; i += 1) await nextNumeric(state, () => {}, 100);
  expect(requests).toBe(2); expect(audio.play).not.toHaveBeenCalled();
  await finishNumeric(state, 1); await nextNumeric(state);
  expect(requests).toBe(2); expect(audio.play).toHaveBeenCalledTimes(1); state.view.unmount();
});

test.each([[.00075, 1], [.001, 0], [.0016668, 0], [-.498, 1], [-.499, 0]])(
  'current numerical clock offset%s follows the conservative quantum contract', async (offset, expected) => {
    const record = unitRecord(), view = await mount(record);
    jest.setSystemTime(1000000); await send(record.preceding_frame);
    await act(async () => { jest.advanceTimersByTime(100); });
    record.frame.sent_at = Date.now() / 1000 + offset; await send(record.frame);
    expect(audio.play).toHaveBeenCalledTimes(expected); view.unmount();
  });

const runtimeDir = process.env.FIRST_LAP_RUNTIME_INPUTS;
const runtimeProof = runtimeDir ? JSON.parse(fs.readFileSync(path.join(runtimeDir, 'backend-frames.json'), 'utf8')) : null;
const runtimeApi = runtimeDir ? JSON.parse(fs.readFileSync(path.join(runtimeDir, 'api-results.json'), 'utf8')) : null;
const capturedDir = process.env.FIRST_LAP_CAPTURED;
(runtimeProof && capturedDir ? test : test.skip).each([
  'first_30hz_phase0_250ms', 'first_30hz_phase0_1000ms', 'first_30hz_phase1_250ms', 'first_30hz_phase1_1000ms',
])('captured recorded/API timetable %s retains ready media and starts once', async name => {
  const cfg = runtimeProof.cases[name];
  const captured = JSON.parse(fs.readFileSync(path.join(capturedDir, name + '.json'), 'utf8'));
  const renders = captured.requests.filter(row => row.key.includes('/render') && row.responseAt);
  const byIndex = new Map(cfg.frames.map(row => [row.original_index, row]));
  const pending = new Map(), requestRows = [], starts = [];
  const view = await mount({ render: {} }), normal = global.fetch;
  let currentSource, position = 0;
  global.fetch = jest.fn((url, init) => {
    if (!url.includes('/render')) return normal(url, init);
    requests += 1;
    const parsed = new URL(url), key = `POST ${parsed.pathname}${parsed.search}`;
    const route = runtimeApi.routes[key]; expect(route.status).toBe(200);
    const ordinal = requestRows.filter(row => row.key === key).length;
    const row = { key, ordinal, sourceAtRequest: currentSource }; requestRows.push(row);
    return new Promise(resolve => pending.set(`${key}:${ordinal}`, () => {
      row.sourceAtReady = currentSource; resolve(response(route.body));
    }));
  });
  const play = audio.play.getMockImplementation();
  audio.play.mockImplementation(async (...args) => {
    if (args[2].valid()) starts.push({ source: currentSource, rate: args[2].rate,
      sha256: args[0].map(part => require('crypto').createHash('sha256')
        .update(Buffer.from(part.replace(/^data:[^,]+,/, ''), 'base64')).digest('hex')) });
    return play(...args);
  });
  const steps = captured.emitted.map(row => ({ type: 'frame', at: row.t, row }));
  for (const row of renders) steps.push({ type: 'response', at: row.responseAt, row });
  steps.sort((a, b) => a.at - b.at);
  const origin = steps[0].at;
  for (const step of steps) {
    const next = step.at - origin;
    const advanceMs = Math.max(0, next - position);
    await act(async () => { jest.advanceTimersByTime(advanceMs); }); position = next;
    if (step.type === 'frame') {
      const frame = clone(byIndex.get(step.row.index).wire); currentSource = step.row.source_s;
      jest.setSystemTime(step.row.wall); frame.sent_at = step.row.sent_at; await send(frame);
    } else {
      const key = `${step.row.key}:${step.row.ordinal}`, finish = pending.get(key);
      if (finish) { pending.delete(key); await act(async () => finish()); }
    }
  }
  summaries.push({ name: `captured_${name}`, handlerClockAssumption: 'logged immediately-pre-fire integer wall',
    requests, requestRows, starts, physicalPlayback: false, originalChannels: 22, producerSafetyRewritten: false,
    declaredSafety: runtimeProof.field_provenance.fixture_only });
  expect(requests).toBe(2); expect(starts).toHaveLength(1);
  expect(starts[0].source).toBeLessThan(354.25); expect(starts[0].source).toBeGreaterThanOrEqual(348.9);
  expect(starts[0].rate).toBe(1.15); expect(starts[0].sha256).toEqual([cfg.numeric_sha256]);
  expect(audio.play.mock.calls[0][0]).toEqual(runtimeApi.routes[requestRows[1].key].body.audio_parts);
  view.unmount();
});

function lineRecord(key = 'lap_time', available = null) {
  const r = unitRecord();
  for (const e of [r.frame.radio.events[0], r.render.event]) e.key = key;
  Object.assign(r.frame.radio, { speech_learned_laps: available === null ? 0 : 3, lap_workload_in_s: available });
  Object.assign(r.frame.radio.lap_window, { immediate_id: r.frame.radio.events[0].id, immediate_safe: true, safe: false, preparable: false, single_lap: false });
  return r;
}

test.each([['lap_time', null], ['personal_best', null], ['lap_time', .08], ['personal_best', .58]])(
  'finish line %s can start once with forecast %s', async (key, budget) => {
    const r = lineRecord(key, budget), view = await mount(r);
    await approach(r);
    expect(requests).toBe(1);
    expect(audio.play).toHaveBeenCalledTimes(1);
    expect(audio.play.mock.calls[0][2].valid()).toBe(true);
    r.frame.radio.lap_window.immediate_safe = false;
    await send(r.frame);
    expect(audio.play.mock.calls[0][2].valid()).toBe(false);
    await send(r.frame);
    expect(audio.play).toHaveBeenCalledTimes(1);
    view.unmount();
  });

test.each([
  ['overlap', r => { r.frame.occupied = true; }],
  ['held', r => { r.frame.radio.session_time = 100; }],
  ['stale', r => { r.frame.radio.source_age_s = .5; }],
  ['braking', r => { r.frame.radio.lap_window.immediate_safe = false; }],
  ['other candidate', r => { r.frame.radio.lap_window.immediate_id = 'other'; }],
  ['unbound', r => { delete r.frame.radio.lap_window.immediate_id; }],
  ['ambiguous', r => { r.frame.radio.lap_window.traffic = 'UNKNOWN'; }],
  ['blocked', r => { r.frame.radio.lap_window.traffic = 'BLOCKED'; }],
  ['close', r => { r.frame.radio.traffic = { nearby: [{ close: true }] }; }],
  ['long', r => { Object.assign(r.render.audio_timing, { duration_s: 4.1, part_seconds: [4.1] }); }],
  ['missing audio', r => { r.render.event.numeric_audio_missing = true; }],
  ['wrong time', r => { r.render.spoken_text = '3? 20? 1'; }],
  ['wrong run', r => { r.render.event.run_id = 'other'; }],
  ['deferred', r => { for (const e of [r.frame.radio.events[0], r.render.event]) Object.assign(e,
    { key: 'lap_time_deferred', immediate: false, deferred_lap: true }); }],
])('finish line guard retains %s restriction', async (_, mutate) => {
  const r = lineRecord(); mutate(r);
  const view = await mount(r); await approach(r);
  expect(audio.play).not.toHaveBeenCalled();
  view.unmount();
});

const finishProof = readEvidence('dual-finish.json');
if (finishProof) test.each(finishProof)('registered unlearned $game finish reaches the selected audio once', async record => {
  const view = await mount(record);
  await approach(record);
  expect(audio.play).toHaveBeenCalledTimes(1);
  expect(audio.play.mock.calls[0][0]).toEqual(record.render.audio_parts);
  expect(audio.play.mock.calls[0][2].valid()).toBe(true);
  await send(record.frame);
  expect(audio.play).toHaveBeenCalledTimes(1);
  view.unmount();
});

test('confirmed rear-only contact permits just the current number; new overlap still blocks', async () => {
  const r = lineRecord('personal_best', .25);
  r.frame.radio.lap_window.traffic = 'REAR_ONLY';
  r.frame.radio.traffic = { nearby: [{ close: true, side: 'behind', gap_estimate_s: .3 }] };
  const view = await mount(r);
  await approach(r);
  expect(audio.play).toHaveBeenCalledTimes(1);
  const opts = audio.play.mock.calls[0][2];
  expect(opts.valid()).toBe(true);
  r.frame.radio.events = [];
  delete r.frame.radio.lap_window.immediate_id;
  await send(r.frame);
  expect(opts.valid()).toBe(false);
  expect(opts.workloadValid()).toBe(true);
  r.frame.occupied = true;
  await send(r.frame);
  expect(opts.workloadValid()).toBe(false);
  view.unmount();
});

test.each([[350, 0], [750, 1]])('a constant 300ms transport delay is deducted from %sms remaining', async (ttl, starts) => {
  const r = lineRecord(), view = await mount(r);
  r.frame.radio.events[0].expires_in_ms = ttl;
  jest.setSystemTime(1000300);
  await send(r.preceding_frame);
  act(() => jest.advanceTimersByTime(100));
  await send(r.frame);
  expect(audio.play).toHaveBeenCalledTimes(starts);
  expect(requests).toBe(starts);
  if (starts) {
    const deadline = audio.play.mock.calls[0][2].startDeadline;
    expect(deadline).toBeLessThanOrEqual(1000850);
    expect(deadline).toBeGreaterThanOrEqual(1000849);
  }
  view.unmount();
});

test.each(['ok', 'overlap', 'unknown side', 'too long', 'unbound', 'stale', 'deferred', 'hazard'])(
  'close front requires a short current official number and a safe road (%s)', async kind => {
    const r = lineRecord('lap_time', 12);
    const { radio } = r.frame;
    radio.workload_in_s = 12;
    radio.lap_window.traffic = 'FRONT_NEAR';
    radio.traffic = { nearby: [{ side: 'ahead', gap_estimate_s: .2 }, { side: 'behind', close: true }] };
    if (kind === 'overlap') r.frame.occupied = true;
    if (kind === 'unknown side') delete radio.traffic.nearby[0].side;
    if (kind === 'too long') Object.assign(r.render.audio_timing, { duration_s: 4.1, part_seconds: [4.1] });
    if (kind === 'unbound') delete radio.lap_window.immediate_id;
    if (kind === 'stale') radio.source_age_s = .5;
    if (kind === 'deferred') radio.events[0].deferred_lap = true;
    if (kind === 'hazard') radio.lap_window.immediate_safe = false;
    const view = await mount(r);
    await approach(r);
    expect(audio.play).toHaveBeenCalledTimes(kind === 'ok' ? 1 : 0);
    if (kind === 'ok') {
      const options = audio.play.mock.calls[0][2];
      expect(options.valid()).toBe(true);
      r.frame.occupied = true;
      await send(r.frame);
      expect(options.valid()).toBe(false);
    }
    view.unmount();
  });

// Optional offline replay. Keep recordings and the selected numeric media out of source.
if (process.env.FIRST_LAP_REPLAY) {
  const runs = JSON.parse(fs.readFileSync(process.env.FIRST_LAP_REPLAY, 'utf8'));
  test.each(runs)('finish replay $tag lap $lap starts $expected time(s)', async record => {
    const view = await mount(record);
    const origin = record.frames[0].t;
    for (const { t, frame } of record.frames) {
      const wall = 1000000 + Math.round((t - origin) * 1000);
      if (wall > Date.now()) act(() => jest.advanceTimersByTime(wall - Date.now()));
      await send({ ...frame, sent_at: wall / 1000 });
    }
    expect(audio.play).toHaveBeenCalledTimes(record.expected);
    if (record.expected) {
      expect(audio.play.mock.calls[0][0]).toEqual(record.render.audio_parts);
      expect(delivery.mock.calls.filter(([, status]) => status === 'started')).toHaveLength(1);
    }
    view.unmount();
  });
}

test.each([['lap_time', 90], ['personal_best', 180]])(
  'a tight confirmed %s can still finish preparation before the original deadline (%sms)', async (key, ttl) => {
    const r = lineRecord(key);
    r.frame.radio.events[0].expires_in_ms = ttl;
    r.frame.radio.lap_window.traffic = 'FRONT_NEAR';
    const state = await pendingNumeric(r, false);
    await act(async () => jest.advanceTimersByTime(20));
    await finishNumeric(state);
    expect(audio.play).toHaveBeenCalledTimes(1);
    expect(audio.play.mock.calls[0][2].startDeadline).toBeLessThanOrEqual(1000101 + ttl);
    state.view.unmount();
  });

test.each(['late', 'withdrawn', 'occupied'])('tight lap fails closed when %s', async reason => {
  const r = lineRecord();
  r.frame.radio.events[0].expires_in_ms = 120;
  const state = await pendingNumeric(r, false);
  if (reason === 'late') await act(async () => jest.advanceTimersByTime(120));
  else await nextNumeric(state, f => {
    if (reason === 'occupied') f.occupied = true;
    else f.radio.events = [];
  });
  await finishNumeric(state);
  expect(audio.play).not.toHaveBeenCalled();
  expect(requests).toBe(1);
  state.view.unmount();
});

test.each(['exact', 'wrong', 'missing', 'other', 'extra', 'mismatch'])(
  'measured selected numeric sentence requires a matching single rendition (%s)', async kind => {
    const r = lineRecord();
    const event = r.render.event;
    event.speech_source = 'selected_sentence';
    if (kind === 'wrong') event.spoken_text = '1분 49초 7입니다.';
    if (kind === 'missing') event.numeric_audio_missing = true;
    if (kind === 'other') event.speech_source = 'other';
    if (kind === 'extra') event.spoken_text += ' 한 바퀴 더.';
    event.speech_text = event.spoken_text;
    event.speech_parts = [kind === 'mismatch' ? '다른 음원' : event.spoken_text];
    const view = await mount(r);
    await approach(r);
    expect(audio.play).toHaveBeenCalledTimes(kind === 'exact' ? 1 : 0);
    if (kind === 'exact') expect(delivery.mock.calls[0][0].rendered_audio.source).toBe('selected_sentence');
    view.unmount();
  });

test.each(['랩타임. 2분 6초 3.', '방금 랩 2분 6초 3입니다.', '2분 6초 3 나왔습니다.', '랩타임은 2분 6초 3입니다.'])(
  'the selected pack can use its same-time alternate %s on the deferred event', async text => {
    const r = unitRecord();
    for (const event of [r.frame.radio.events[0], r.render.event]) {
      Object.assign(event, { key: 'lap_time_deferred', immediate: false, deferred_lap: true,
        speech_text: '2분 6초 3입니다.', expires_in_ms: 22000 });
    }
    Object.assign(r.render.event, { speech_source: 'selected_sentence', speech_text: text,
      speech_parts: [text], spoken_text: text });
    const view = await mount(r);
    await approach(r);
    expect(audio.play).toHaveBeenCalledTimes(1);
    view.unmount();
  });
