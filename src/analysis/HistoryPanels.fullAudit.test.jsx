import React from 'react';
import { render, screen } from '@testing-library/react';
import { LongTermMemoryPanel } from './HistoryPanels';
import { OBSERVATION_CONTRACT } from './analysisShared';
import fixtures from '../testFixtures/fullAuditRecordedConsumers.json';
const support={status:'AVAILABLE',sample_count:1,total_count:1,coverage:1};
const renderAggregate=aggregate=>render(<LongTermMemoryPanel currentMemory={{current_out_lap:{available:true,aggregate}}}/>);
test('old available warmup zeros cannot certify pedal/steer measurements',()=>{
  const aggregate={brake_events_median:0,steering_work_deg_median:0};const original=JSON.stringify(aggregate);
  renderAggregate(aggregate);for(const label of ['Brake events','Steering work'])expect(screen.getByText(label).parentElement).toHaveTextContent('--');
  expect(JSON.stringify(aggregate)).toBe(original);
});
test('per metric gates preserve independent thermal values and supported zero; null is unavailable',()=>{
  renderAggregate({observation_contract_version:OBSERVATION_CONTRACT,brake_events_median:0,steering_work_deg_median:null,
    surface_temp_delta_c_median:2.5,pressure_delta_kpa_median:0,support:{brake_events_median:support,steering_work_deg_median:support,
      surface_temp_delta_c_median:support,pressure_delta_kpa_median:support}});
  expect(screen.getByText('Brake events').parentElement).toHaveTextContent('0.0');expect(screen.getByText('Steering work').parentElement).toHaveTextContent('--');
  expect(screen.getByText('Surface temp Δ').parentElement).toHaveTextContent('+2.50');expect(screen.getByText('Pressure Δ').parentElement).toHaveTextContent('0.00');
});
test('frozen D synthetic channel-removal object with original thermal evidence stays nonmutating',()=>{
  const raw=JSON.stringify(fixtures.synthetic_channel_removal);renderAggregate(fixtures.synthetic_channel_removal.aggregate);
  expect(screen.getByText('Brake events').parentElement).toHaveTextContent('--');expect(screen.getByText('Steering work').parentElement).toHaveTextContent('--');
  for(const [label,key] of [['Surface temp Δ','surface_temp_delta_c_median'],['Pressure Δ','pressure_delta_kpa_median']]){
    if(fixtures.synthetic_channel_removal.aggregate.support[key].status==='AVAILABLE')expect(screen.getByText(label).parentElement).not.toHaveTextContent('--');
  }
  expect(JSON.stringify(fixtures.synthetic_channel_removal)).toBe(raw);
});
