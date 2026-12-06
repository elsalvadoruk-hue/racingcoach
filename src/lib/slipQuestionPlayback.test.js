import { createSlipQuestionPlayback } from './slipQuestionPlayback';

const target = () => ({ schema_version: 1, game: 'iracing', run_id: 'run', generation: 2, lap: 7, corner_id: 'C2',
  observed_pct: .3, next_corner_pct: .5, issued_at_s: 1000, source_observed_at_s: 1000, start_by_s: 1005, expires_at_s: 1020,
  available: true, completed_at: 995, comparison_token: null });
const source = () => ({ connected: true, snapshot: { run_id: 'run', lap_number: 7, distance_pct: .31, session_time: 100 },
  scope: { game: 'iracing', run_id: 'run', generation: 2, lap: 7, corner_id: 'C2', next_corner_pct: .5,
    observed_at: 1000, corner_in_progress: false }, packet: { state: 'completed', validity: 'PROVISIONAL', run_id: 'run', generation: 2,
    lap: 7, corner_id: 'C2', completed_at: 995 } });

test('LMU answers retain all source boundaries and cancel on a game switch', () => {
  const current = source(); current.scope.game = 'lmu';
  Object.assign(current.packet,{game:'lmu',source:'LMU_PYTHON',source_basis:'lmu_sdk_body_beta_v1',method:'body_beta_v1'});
  const guard = createSlipQuestionPlayback({...target(),game:'lmu'}, () => current, () => 1000000);
  expect(guard.valid()).toBe(true);
  current.scope.game = 'iracing';
  expect(guard.whilePlaying()).toBe(false);
  current.scope.game = 'lmu';
  expect(guard.whilePlaying()).toBe(false);
});

test('LMU cannot play a packet with another game or a missing SDK basis', () => {
  for (const extra of [{game:'iracing'}, {source:'IRACING_LIVE'}, {source_basis:null}, {method:'body_rear_v1'}]) {
    const current=source(); current.scope.game='lmu';
    Object.assign(current.packet,{game:'lmu',source:'LMU_PYTHON',source_basis:'lmu_sdk_body_beta_v1',method:'body_beta_v1'},extra);
    expect(createSlipQuestionPlayback({...target(),game:'lmu'},()=>current,()=>1000000).valid()).toBe(false);
  }
});

test('start deadline does not truncate an already playing four-second clip', () => {
  let now = 1000; const current = source(), guard = createSlipQuestionPlayback(target(), () => current, () => now * 1000);
  expect(guard.valid()).toBe(true);
  now = 1006; current.scope.observed_at = now; current.snapshot.distance_pct = .32;
  expect(guard.valid()).toBe(false);
  expect(guard.whilePlaying()).toBe(true);
  now = 1020; current.scope.observed_at = now;
  expect(guard.whilePlaying()).toBe(false);
});

test('next corner, lap, generation, disconnect, missing position and stale source cancel permanently', () => {
  for (const change of [s => { s.snapshot.distance_pct = .5; }, s => { s.snapshot.lap_number = 8; },
    s => { s.scope.generation = 3; }, s => { s.connected = false; }, s => { s.snapshot.distance_pct = null; },
    s => { s.scope.observed_at = 998; }, s => { s.scope.corner_id = 'C3'; }, s => { s.scope.corner_in_progress = true; }]) {
    const current = source(), guard = createSlipQuestionPlayback(target(), () => current, () => 1000000);
    expect(guard.valid()).toBe(true); change(current); expect(guard.whilePlaying()).toBe(false);
    Object.assign(current, source()); expect(guard.whilePlaying()).toBe(false);
  }
});

test('accepted distance and source clock rewinds cannot return after catching up', () => {
  const current = source(), guard = createSlipQuestionPlayback(target(), () => current, () => 1000000);
  expect(guard.valid()).toBe(true); current.snapshot.distance_pct = .4; expect(guard.whilePlaying()).toBe(true);
  current.snapshot.distance_pct = .39; expect(guard.whilePlaying()).toBe(false);
  current.snapshot.distance_pct = .41; expect(guard.whilePlaying()).toBe(false);
  let now = 1000;
  const clockSource = source(), clockGuard = createSlipQuestionPlayback(target(), () => clockSource, () => now * 1000);
  expect(clockGuard.valid()).toBe(true); now = 1001; clockSource.scope.observed_at = now;
  expect(clockGuard.whilePlaying()).toBe(true); clockSource.scope.observed_at = 1000.5;
  expect(clockGuard.whilePlaying()).toBe(false);
});

test('older status waits for the existing poll without treating it as a rewind or extending the start deadline', async () => {
  let now = 1000; const current = source(); current.scope.observed_at = 999.8; current.snapshot.distance_pct = .29;
  current.scope.corner_id = 'C1'; current.scope.next_corner_pct = .3;
  const guard = createSlipQuestionPlayback(target(), () => current, () => now * 1000);
  const sleep = jest.fn(async () => { now += .05; Object.assign(current, source()); current.scope.observed_at = now; });
  expect(await guard.waitUntilReady(() => true, sleep)).toBe(true);
  expect(sleep).toHaveBeenCalledTimes(1); expect(guard.startDeadline).toBe(1005000);
});

test('pending status cannot wait beyond the start deadline or a cancelled question', async () => {
  let now = 1000; const current = source(); current.scope.observed_at = 999.8;
  const guard = createSlipQuestionPlayback(target(), () => current, () => now * 1000);
  expect(await guard.waitUntilReady(() => true, async () => { now = 1005; })).toBe(false);
  expect(await createSlipQuestionPlayback(target(), () => source(), () => 1000000).waitUntilReady(() => false)).toBe(false);
});

test('unknown replies still require the same finite target; in-progress is permitted only for unavailable replies', () => {
  const current = source(); current.scope.corner_in_progress = true;
  const guard = createSlipQuestionPlayback({ ...target(), available: false, completed_at: null }, () => current, () => 1000000);
  expect(guard.valid()).toBe(true);
  for (const bad of [null, { ...target(), next_corner_pct: null }, { ...target(), generation: null },
    { ...target(), schema_version: 2 }, { ...target(), available: 'false' }, { ...target(), observed_pct: NaN }]) {
    expect(createSlipQuestionPlayback(bad, () => source(), () => 1000000).valid()).toBe(false);
  }
});

test('newer spotter position cancels at the next corner, older spotter position cannot rewind current status', () => {
  const current = source(); current.radio = { connected: true, run_id: 'run', lap_number: 7, session_time: 99, distance_pct: .2 };
  const guard = createSlipQuestionPlayback(target(), () => current, () => 1000000);
  expect(guard.valid()).toBe(true);
  current.radio = { ...current.radio, session_time: 101, distance_pct: .5 };
  expect(guard.whilePlaying()).toBe(false);
});

test('late invalidation or comparison receipt withdrawal cancels a queued or playing comparison', () => {
  for (const change of [p => { p.validity = 'INVALID'; }, p => { p.comparison_token = null; }, p => { p.completed_at = 996; }]) {
    const current = source(); current.packet.comparison_token = 'receipt';
    const guard = createSlipQuestionPlayback({ ...target(), comparison_token: 'receipt' }, () => current, () => 1000000);
    expect(guard.valid()).toBe(true); change(current.packet);
    expect(guard.whilePlaying()).toBe(false);
  }
});
