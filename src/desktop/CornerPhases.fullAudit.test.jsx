import React from 'react';
import { render, screen } from '@testing-library/react';
import CornerPhases from './CornerPhases';
import { OBSERVATION_CONTRACT } from '../analysis/analysisShared';
import fixtures from '../testFixtures/fullAuditRecordedConsumers.json';

let playSpy;
beforeEach(() => {
  playSpy = jest.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
});
afterEach(() => playSpy.mockRestore());

const support={status:'AVAILABLE',sample_count:10,total_count:10,coverage:1,required_channels:['SessionTime'],source_units:{SessionTime:'s'},source_stage:'DISTANCE_GRID_FROM_SOURCE_TIME',window:{distance_pct:[.1,.2]}};
const phase=delta_s=>({delta_s,support:{target:support,reference:support}});
const corner=()=>({delta_s:.1,first_deviation:{event:'brake_release',delta_m:9},phases:{observation_contract_version:OBSERVATION_CONTRACT,braking:phase(0),rotation:phase(-.05),drive:phase(.1),straight_after:phase(.2)}});
test.each(['explicit-gap','unusable','unversioned','unsupported'])('withholds old finite values and causal carry/deviation for %s',reason=>{
  const value=corner();if(reason==='explicit-gap')value.issue_type='DATA_GAP';if(reason==='unusable')value.measurement_usable=false;
  if(reason==='unversioned')delete value.phases.observation_contract_version;if(reason==='unsupported')value.phases.braking.support={target:{...support,sample_count:0},reference:support};
  const original=JSON.stringify(value);const view=render(<CornerPhases corner={value}/>);
  expect(view.container.querySelector('[data-phase=braking] dd')).toHaveTextContent('—');expect(screen.queryByText(/처음 달라진 조작/)).toBeNull();
  expect(screen.queryByText(/탈출 속도 차이가/)).toBeNull();expect(JSON.stringify(value)).toBe(original);
});
test('versioned supported finite zero, signed values and current causal view survive',()=>{
  render(<CornerPhases corner={corner()}/>);expect(screen.getByText('+0.00초')).toBeInTheDocument();expect(screen.getByText('−0.05초')).toBeInTheDocument();
  expect(screen.getByText(/처음 달라진 조작/)).toBeInTheDocument();expect(screen.getByText(/탈출 속도 차이가/)).toBeInTheDocument();
});
test.each(fixtures.recorded)('pinned D recorded consumer preserves only supported values: $source_id',row=>{
  const raw=JSON.stringify(row.corner),view=render(<CornerPhases corner={row.corner}/>);
  for(const cell of view.container.querySelectorAll('[data-phase]')){
    const phase=row.corner.phases[cell.dataset.phase],supported=phase?.support?.target?.status==='AVAILABLE' && phase?.support?.reference?.status==='AVAILABLE';
    const value=phase?.delta_s;
    expect(cell.querySelector('dd')).toHaveTextContent(supported && Number.isFinite(value)?`${value<0?'−':'+'}${Math.abs(value).toFixed(2)}초`:'—');
  }
  expect(JSON.stringify(row.corner)).toBe(raw);expect(HTMLMediaElement.prototype.play).not.toHaveBeenCalled();
});
test.each(fixtures.legacy)('old recorded cached values remain unverified without relabelling: $source_id',row=>{
  const raw=JSON.stringify(row.corner),view=render(<CornerPhases corner={row.corner}/>);
  for(const cell of view.container.querySelectorAll('[data-phase] dd'))expect(cell).toHaveTextContent('—');
  expect(screen.queryByText(/처음 달라진 조작/)).toBeNull();expect(JSON.stringify(row.corner)).toBe(raw);
});
test('self-contained projections keep content hashes/pointers and separate synthetic channel removal',()=>{
 for(const row of [...fixtures.recorded,...fixtures.legacy]){expect(row.provenance.source_sha256).toMatch(/^[a-f0-9]{64}$/);expect(row.provenance.record_pointer).toMatch(/^\//);}
 expect(fixtures.synthetic_channel_removal.classification).toBe('SYNTHETIC_CHANNEL_REMOVAL_FROM_PINNED_RECORDED_CONTEXT');expect(fixtures.synthetic_channel_removal.historical_claim).toBe(false);
});
