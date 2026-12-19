import { controlSpeechFits, radioSpeechBudget, selectedAudioTiming, speechPlaybackRate, straightSpeechFits } from './radioSpeechTiming';

const timing = durations => ({ version: 1, basis: 'selected_audio_bytes',
  duration_s: durations.reduce((a, b) => a + b, 0), part_seconds: durations,
  part_sha256: durations.map(() => 'a'.repeat(64)) });
const info = { key: 'position', engineer: 'spotter', priority: 1, speech_required_s: 9 };

test('control speech uses actual parts, fresh progress and the shorter learned approach', () => {
  const e = { ...info, key: 'control_tc_wheelspin', run_id: 'r', control_window: 'straight', control_parts: 2 };
  const p = { audio: ['call', 'trial'], audioTiming: timing([1, 1.915]), droppedParts: 0 };
  const s = { connected: true, quiet: true, run_id: 'r', session_time: 5, source_age_s: .1, workload_in_s: 8.38, corner_in_s: 7.5 };
  const a = { run: 'r', at: 5, receivedAt: 1000, transportAge: .1, advancing: true };
  const fits = (sample = {}, approach = {}, prepared = {}, event = {}) =>
    controlSpeechFits({ ...e, ...event }, { ...p, ...prepared }, { ...s, ...sample }, { ...a, ...approach }, 1100, { rate: 1 });
  expect(fits()).toBe(true);
  for (const sample of [{ quiet: false }, { source_age_s: .31 }, { workload_in_s: null },
    { corner_in_s: null }, { corner_in_s: 7.2 }, { control_workload_in_s: null }, { control_workload_in_s: 7.2 },
    { session_time: 5.1 }, { run_id: 'new' }]) expect(fits(sample)).toBe(false);
  for (const approach of [{ advancing: false }, { transportAge: null }, { receivedAt: 500 }, { receivedAt: 1200 }]) expect(fits({}, approach)).toBe(false);
  for (const prepared of [{ droppedParts: 1 }, { audioTiming: null }, { audio: ['one'] }]) expect(fits({}, {}, prepared)).toBe(false);
  expect(fits({}, {}, {}, { control_window: 'pit' })).toBe(false);
  expect(fits({ workload_in_s: null }, { advancing: false }, {}, { control_window: 'pit', key: 'control_abs_wet_map' })).toBe(true);
});

test('multipart whole duration follows retained part count and its own absolute rate', () => {
  const prepared = { audio: ['first', 'last'], audioTiming: timing([2.6, 1.2]) };
  expect(radioSpeechBudget(info, prepared, { rate: 1.3, spotterRate: 1 })).toBeCloseTo(3.8 / 1.3 + .55);
  const retained = { audio: 'first', audioTiming: timing([2.6]) };
  expect(radioSpeechBudget(info, retained, { rate: 1.3, spotterRate: 1 })).toBeCloseTo(3.1);
});

test('a prepended fallback or invalid part withdraws measured timing and preserves conservative estimates', () => {
  expect(selectedAudioTiming(timing([2]), ['fallback', 'first'])).toBeNull();
  expect(radioSpeechBudget(info, { audio: ['fallback', 'first'], audioTiming: timing([2]), speechRequiredS: 11 }, {})).toBe(11);
  expect(radioSpeechBudget(info, { audio: 'first', audioTiming: timing([NaN]), speechRequiredS: 5 }, {})).toBe(9);
  expect(selectedAudioTiming({ ...timing([2]), duration_s: 3 }, 'first')).toBeNull();
});

test('applied speed is clamped exactly like output and may be frozen through pending routing', () => {
  const prepared = { audio: 'selected', audioTiming: timing([2.6]) };
  expect(speechPlaybackRate(info, prepared.audio, { spotterRate: 2 })).toBe(1.4);
  expect(speechPlaybackRate(info, prepared.audio, { spotterRate: .5 })).toBe(1);
  expect(radioSpeechBudget(info, prepared, { spotterRate: 1.4 }, 1)).toBeCloseTo(3.1);
  expect(speechPlaybackRate({ ...info, key: 'formation_brief' }, ['one', 'two'], { rate: 1.4 })).toBe(1.15);
});

test.each([2, 3])('priority %s is exempt even when a very long selected payload has measured timing', priority => {
  expect(radioSpeechBudget({ ...info, priority }, { audio: 'long', audioTiming: timing([90]) }, {})).toBeNull();
});

test('straight briefs require whole selected timing, independent of permissive generic information policy', () => {
  const brief = { ...info, key: 'straight_brief' };
  expect(radioSpeechBudget(brief, undefined, {})).toBeUndefined();
  expect(radioSpeechBudget(brief, { audio: ['number', 'label'], audioTiming: timing([2]) }, {})).toBeUndefined();
  expect(straightSpeechFits({ workload_in_s: null, speech_hold_s: -1 }, 2)).toBe(false);
  expect(straightSpeechFits({ workload_in_s: 3, corner_in_s: null }, 2)).toBe(false);
  expect(straightSpeechFits({ workload_in_s: 3, source_age_s: .2 }, 2.5, .3)).toBe(false);
  expect(straightSpeechFits({ workload_in_s: 3, source_age_s: .1 }, 2.5, .2)).toBe(true);
  expect(straightSpeechFits({ workload_in_s: 3, corner_in_s: 2.6, source_age_s: .1 }, 2.5, .2)).toBe(false);
  expect(straightSpeechFits({ workload_in_s: 3, brief_workload_in_s: 30 }, 4)).toBe(false);
  expect(straightSpeechFits({ workload_in_s: 30 }, 2)).toBe(false);
  expect(straightSpeechFits({ workload_in_s: 30, source_age_s: null }, 2)).toBe(false);
  expect(straightSpeechFits({ workload_in_s: 30, source_age_s: NaN }, 2)).toBe(false);
  expect(straightSpeechFits({ workload_in_s: 3, source_age_s: 0 }, 2)).toBe(true);
});
