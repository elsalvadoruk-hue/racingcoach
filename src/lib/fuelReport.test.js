import { currentFuelView, fuelFrameCurrent, fuelNumberCanStart } from './fuelReport';

const frame = { run_id: 'a', lap_number: 8, session_state: 4, session_time: 330, session_flags: 0,
  on_pit_road: false, on_track: true, is_replay: false, track_surface: 3, pit_sv_flags:16, pit_sv_fuel:33, fuel_l: 2.4 };
const guard = { at: 329.7, lap: 8, fuel: 2.5, litres: 25, setting: 33 };
const wall = { game:'iracing', race_plan:{run_id:'a'}, fuel_sample_time:329, fuel_quantity_status:'CURRENT', fuel_recommended_l:25 };

test.each([2, null])('a revised stop decision revokes automatic speech with litres %s', litres => {
  const box = {...guard, litres, call:'BOX', endpoint:9, reserve:.5, own_stops:0};
  const latest = {...wall, fuel_sample_time:330, fuel_call:'BOX', fuel_recommended_l:2, finish_crossing_lap:9,
    own_stops:0, reserve_laps:.5, fuel_finish_shortfall_l:2.55};
  const valid = change => fuelFrameCurrent(box, frame, 'a', {...latest, ...change});
  expect(valid({})).toBe(true);
  expect(valid({fuel_call:null, fuel_finish_shortfall_l:0})).toBe(false);
  expect(valid({fuel_call:'STOP'})).toBe(false);
  expect(valid({pit_entry_passed:true})).toBe(false);
  expect(valid({fuel_call_save_pct:6})).toBe(false);
  expect(valid({fuel_call:null, fuel_sample_time:329})).toBe(true);
  expect(valid({fuel_call:null, race_plan:{run_id:'other'}})).toBe(true);
  for (const change of [{fuel_recommended_l:3}, {finish_crossing_lap:10}, {own_stops:1},
    {fuel_quantity_status:'RECHECK'}, {reserve_laps:.7}, {finish_provisional:true}]) {
    expect(valid(change)).toBe(litres == null);
  }
});

test('automatic reserve and shortage statements cannot survive a change of verdict', () => {
  const latest = {...wall, fuel_sample_time:330, fuel_recommended_l:2};
  for (const call of ['RESERVE', 'SMALL_DEFICIT', 'BORDERLINE']) {
    const issued = {...guard, litres:null, call};
    expect(fuelFrameCurrent(issued, frame, 'a', {...latest, fuel_call:call})).toBe(true);
    expect(fuelFrameCurrent(issued, frame, 'a', {...latest, fuel_call:null})).toBe(false);
  }
});

test('only current general strategy can continue across the timing line and pit entry', () => {
  const crossing = {...frame, lap_number:9, distance_pct:.01};
  const latest = {...wall, fuel_sample_time:330, fuel_call:'STOP', fuel_notices:{pit_soon:'SOON'}};
  const notice = {...guard, litres:null, call:'STOP', notice:'pit_soon', detail:'SOON'};
  const valid = (s, v=latest) => fuelFrameCurrent(notice, {...crossing, ...s}, 'a', v);
  expect(valid({})).toBe(true);
  expect(valid({lap_number:8, distance_pct:.98})).toBe(true);
  for (const change of [{lap_number:10}, {lap_number:7}, {session_time:346}, {on_pit_road:true},
    {is_replay:true}, {fuel_recheck:true}, {run_id:'b'}, {fuel_l:4}]) expect(valid(change)).toBe(false);
  expect(valid({}, {...latest, fuel_notices:{}})).toBe(false);
  expect(valid({}, {...latest, fuel_call:null})).toBe(false);
  expect(fuelFrameCurrent({...guard, litres:null, call:'BOX'}, crossing, 'a', null)).toBe(false);
  expect(fuelFrameCurrent({...guard, purpose:'add'}, crossing, 'a', null)).toBe(false);
});

test('the rejoin position and tyre setting remain part of an automatic radio decision', () => {
  const issued = {...guard, litres:null, call:'STOP', wheels:15};
  const tyres = {...issued, notice:'tyre_plan', detail:'tyre_keep tyre_setting_on'};
  const pit = {...issued, notice:'pit_two', detail:'REJOIN:2'};
  const fresh = {...frame, pit_sv_flags:31, declared_wet:false};
  const latest = {...wall, fuel_sample_time:330, fuel_call:'STOP',
    fuel_notices:{pit_two:pit.detail, tyre_plan:tyres.detail}};
  for (const issue of [tyres, pit]) {
    expect(fuelFrameCurrent(issue, fresh, 'a', latest)).toBe(true);
    expect(fuelFrameCurrent(issue, {...fresh, pit_sv_flags:16}, 'a', latest)).toBe(false);
    expect(fuelFrameCurrent(issue, {...fresh, on_pit_road:true}, 'a', latest)).toBe(false);
    for (const fuel_notices of [{}, {pit_two:'REJOIN:1', tyre_plan:'tyre_keep'}, {pit_two:'RUN_DRY'}]) {
      expect(fuelFrameCurrent(issue, fresh, 'a', {...latest, fuel_notices})).toBe(false);
    }
  }
  expect(fuelFrameCurrent(tyres, {...fresh, declared_wet:true}, 'a', latest)).toBe(false);
  expect(fuelFrameCurrent(pit, {...fresh, declared_wet:true}, 'a', latest)).toBe(true);
});

test('the same litres cannot preserve an obsolete answer about finishing or saving', () => {
  const snapshot = { ...wall, fuel_sample_time:330, fuel_evidence:{verdict:'SHORT'}, fuel_finish_shortfall_l:.25,
    fuel_target_l_per_lap:2.125, fuel_save_target_l_per_lap:2.375, fuel_goal_save_pct:.8, fuel_save_mode:'finish',
    fuel_save_feasible:true, reserve_laps:.3, stops_needed:1 };
  for (const reply of [
    {purpose:'add'},
    {purpose:'advice', stops:1, feasible:true, shortfall:'0.2', target:'2.12'},
    {purpose:'saving', mode:'finish', saving:true, target:'2.38'},
  ]) {
    const full = {...guard, ...reply, reserve:.3, verdict:'SHORT', short:true};
    const permits = change => fuelFrameCurrent(full, frame, 'a', {...snapshot, ...change});
    expect(permits({})).toBe(true);
    expect(fuelFrameCurrent({...full, run:'other'}, frame, 'a', snapshot)).toBe(false);
    for (const change of [{fuel_evidence:{verdict:'BORDERLINE'}}, {fuel_finish_shortfall_l:0},
      {fuel_no_stop_longer:true}, {fuel_next_stop_full:true}, {reserve_laps:.5}]) {
      expect(permits(change)).toBe(false);
      expect(permits({...change, fuel_sample_time:329})).toBe(true);
    }
    for (const change of [{fuel_target_l_per_lap:2.2}, {fuel_finish_shortfall_l:.35}, {stops_needed:2},
      {fuel_save_feasible:false}]) expect(permits(change)).toBe(reply.purpose !== 'advice');
    for (const change of [{fuel_save_mode:'reserve'}, {fuel_goal_save_pct:0}, {fuel_save_target_l_per_lap:2.39}]) {
      expect(permits(change)).toBe(reply.purpose !== 'saving');
    }
  }
});

test('a new pit-wall calculation can withdraw a same-amount answer before or during playback', () => {
  const reply = { ...guard, purpose:'add', litres:0, endpoint:17, may_extend:true, extension_risk:'RESERVE' };
  const status = { ...wall, fuel_sample_time:330, finish_may_extend:true, fuel_recommended_l:0,
    finish_crossing_lap:17, fuel_extension_risk:'RESERVE' };
  expect(fuelFrameCurrent(reply, frame, 'a', status)).toBe(true);
  for (const change of [{fuel_extension_risk:'SHORT'}, {finish_may_extend:false}, {finish_may_shorten:true},
    {finish_crossing_lap:18}, {fuel_recommended_l:1}, {finish_provisional:true}, {fuel_quantity_status:'RECHECK'}]) {
    const newer = { ...status, ...change };
    expect(fuelFrameCurrent(reply, frame, 'a', newer)).toBe(false);
    expect(fuelFrameCurrent(reply, frame, 'a', { ...newer, fuel_sample_time:329 })).toBe(true);
    expect(fuelFrameCurrent(guard, frame, 'a', newer)).toBe(true);
  }
});

test('an explicit answer is valid only in the same caution state, automatic quantities still wait', () => {
  for (const flags of [8, 0x100, 0x4000, 0x8000, 0xc000]) {
    const yellow = { ...frame, session_flags:flags };
    const reply = { ...guard, purpose:'add', caution:flags };
    expect(fuelFrameCurrent(guard, yellow, 'a')).toBe(false);
    expect(fuelFrameCurrent(reply, yellow, 'a')).toBe(true);
    expect(fuelFrameCurrent(reply, frame, 'a')).toBe(false);
    expect(fuelFrameCurrent(reply, { ...yellow, session_flags:flags | 0x10 }, 'a')).toBe(false);
    expect(fuelFrameCurrent(reply, { ...yellow, session_flags:flags | 1 }, 'a')).toBe(false);
  }
});

test('passing a known entry cancels both the box and the attached fuel even before the lap changes', () => {
  for (const litres of [25, null]) {
    const pending = { ...guard, litres, entry_pct:.93 };
    expect(fuelFrameCurrent(pending, { ...frame, distance_pct:.929 }, 'a')).toBe(true);
    for (const distance_pct of [.93, .94, .99, null, undefined, -1]) {
      expect(fuelFrameCurrent(pending, { ...frame, distance_pct }, 'a')).toBe(false);
    }
  }
});

test('the pit entry cutoff applies to a new number, not to an ongoing sentence or box-only call', () => {
  const pending = { ...guard, entry_at:336 };
  expect(fuelNumberCanStart(pending, frame)).toBe(true);
  const now = { ...frame, session_time:330.01 };
  expect(fuelNumberCanStart(pending, now)).toBe(false);
  expect(fuelFrameCurrent(pending, now, 'a')).toBe(true);
  expect(fuelNumberCanStart({ ...pending, litres:null }, now)).toBe(true);
  expect(fuelNumberCanStart(guard, now)).toBe(true);
  expect(fuelNumberCanStart(undefined, now)).toBe(true);
});

test('pit lane, refuelling, stale and reconfigured frames revoke the number before playback', () => {
  expect(fuelFrameCurrent(guard, frame, 'a')).toBe(true);
  expect(fuelFrameCurrent(guard, frame, 'b')).toBe(false);
  for (const change of [{ is_replay:true }, { on_track:false }, { on_pit_road:true }, { fuel_l:8 },
    { session_state:5 }, { session_flags:1 }, { session_time:345 }, { session_time:320 },
    { pit_sv_flags:0 }, { pit_sv_fuel:25 }, { track_surface:0 }, { lap_number:9 }]) {
    expect(fuelFrameCurrent(guard, { ...frame, ...change }, 'a')).toBe(false);
  }
  expect(fuelFrameCurrent({ ...guard, litres:null }, { ...frame, pit_sv_flags:0 }, 'a')).toBe(true);
  expect(fuelFrameCurrent({ ...guard, litres:null }, { ...frame, on_pit_road:true }, 'a')).toBe(false);
  expect(fuelFrameCurrent(undefined, null, 'a')).toBe(true);
});

test('a held clock correction cancels an issued number even after the same setting returns', () => {
  const issued = { ...guard, revision: 4 };
  const r = { ...frame, fuel_revision: 4 };
  expect(fuelFrameCurrent(issued, r, 'a')).toBe(true);
  for (const change of [{fuel_recheck:true}, {fuel_revision:5}]) {
    const f = { ...r, ...change };
    expect(fuelFrameCurrent(issued, f, 'a')).toBe(false);
    expect(currentFuelView({ ...wall, fuel_revision:4 }, {}, 'iracing', 'a', true, f).fuel_recommended_l).toBeNull();
  }
});

test('box-only speech ignores fuel settings but not an expired approach', () => {
  const box = { ...guard, litres:null, revision:7, approach_revision:3 };
  const now = { ...frame, fuel_revision:8, fuel_approach_revision:3, pit_sv_fuel:5 };
  expect(fuelFrameCurrent(box, now, 'a')).toBe(true);
  expect(fuelFrameCurrent({ ...box, litres:25, setting:5 }, now, 'a')).toBe(false);
  for (const change of [{fuel_approach_revision:4}, {fuel_approach_revision:null}, {on_pit_road:true},
    {tow_time_s:1}, {fuel_recheck:true}]) {
    expect(fuelFrameCurrent(box, { ...now, ...change }, 'a')).toBe(false);
  }
});

test('an incomplete or towed current frame cannot sustain a previous pit amount', () => {
  for (const change of [{ fuel_l:null }, { fuel_l:-1 }, { tow_time_s:1 }, {on_pit_road:null},
    { fuel_l:9 }, { session_time:331 }]) {
    const old = { ...wall, fuel_l:2.5 };
    expect(currentFuelView(old, {}, 'iracing', 'a', true, { ...frame, ...change })?.fuel_recommended_l ?? null).toBeNull();
  }
});

test('status can update the recommendation while another call owns the speakers', () => {
  const live = { ...wall, fuel_recommended_l:24, fuel_sample_time:329.8 };
  const select = (f, s, active = true) => currentFuelView(wall, { connected: true, pit_wall: s }, 'iracing', 'a', active, f);
  expect(select(frame, live)).toBe(live);
  expect(select(frame, { ...live, game:'lmu' })).toBe(wall);
  expect(select(frame, live, false)).toBeNull();
  expect(select({ ...frame, on_pit_road:true }, live).fuel_recommended_l).toBeNull();
  expect(select({ ...frame, session_time:333 }, live)).toBeNull();
  expect(select({ ...frame, run_id:'b' }, live)).toBeNull();
});
