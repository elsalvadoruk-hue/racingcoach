import { radioSpeechBudget, selectedAudioTiming, speechPlaybackRate } from './radioSpeechTiming';

const timing = durations => ({ version: 1, basis: 'selected_audio_bytes',
  duration_s: durations.reduce((a, b) => a + b, 0), part_seconds: durations,
  part_sha256: durations.map(() => 'a'.repeat(64)) });
const info = { key: 'position', engineer: 'spotter', priority: 1, speech_required_s: 9 };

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
