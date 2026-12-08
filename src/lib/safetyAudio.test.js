import { safetyAudioClass, safetyAudioRank } from './safetyAudio';

test('only source-backed safety categories gain preemption rather than every priority2 report', () => {
  for (const key of ['left', 'right', 'both', 'clear_left', 'clear_right', 'clear_all', 'hold', 'hold_two_left']) {
    expect(safetyAudioClass({ key, priority: 3 })).toBe('overlap');
  }
  expect(safetyAudioClass({ key: 'red', priority: 2 })).toBe('red');
  expect(safetyAudioClass({ key: 'caution', priority: 2 })).toBe('caution');
  for (const key of ['hazard_slow_ahead', 'hazard_off_ahead', 'yellow', 'debris']) {
    expect(safetyAudioClass({ key, priority: 2 })).toBe('hazard');
  }
  for (const key of ['position', 'pit_soon', 'repair', 'fuel_low', 'test', 'unavailable']) {
    expect(safetyAudioClass({ key, priority: 2 })).toBeUndefined();
  }
  expect(safetyAudioClass({ key: 'red', priority: 1 })).toBeUndefined();
});

test('safety ordering keeps overlap first and red ahead of lower warning classes', () => {
  expect(safetyAudioRank('overlap')).toBeGreaterThan(safetyAudioRank('red'));
  expect(safetyAudioRank('red')).toBeGreaterThan(safetyAudioRank('caution'));
  expect(safetyAudioRank('caution')).toBeGreaterThan(safetyAudioRank('hazard'));
  expect(safetyAudioRank(undefined)).toBe(0);
  expect(safetyAudioRank('__proto__')).toBe(0);
});
