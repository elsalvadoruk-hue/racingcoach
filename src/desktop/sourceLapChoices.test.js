import React from 'react';
import {render,screen} from '@testing-library/react';
import {sourceLapChoices} from './sourceLapChoices';

test('a complete lap stays selected when an earlier partial fragment shares its simulator number',()=>{
  const choices=sourceLapChoices([
    {lap_number:1,status:'PARTIAL',sample_range:[1844,2144]},
    {lap_number:1,status:'VALID',lap_time_s:123.6912,sample_range:[14372,21324]},
    {lap_number:2,status:'VALID',lap_time_s:108.9228},
  ]);
  render(<select aria-label="Recorded lap" defaultValue="1">{choices.map(lap=><option key={lap.choiceValue}
    value={lap.choiceValue} disabled={lap.otherSegment}>{lap.status} {lap.lap_time_s}</option>)}</select>);
  expect(screen.getByRole('combobox',{name:'Recorded lap'}).selectedOptions[0].textContent).toContain('123.6912');
  expect(choices.filter(lap=>lap.choiceValue==='1')).toHaveLength(1);
  expect(choices[0].otherSegment).toBe(true);
});

test('a selected clean fragment wins among partial fragments without renumbering the lap',()=>{
  const choices=sourceLapChoices([
    {lap_number:1,status:'PARTIAL',sample_range:[0,300],selection_roles:['TARGET']},
    {lap_number:1,status:'PARTIAL',sample_range:[1000,3000]},
  ]);
  expect(choices[0].choiceValue).toBe('1');
  expect(choices[1].otherSegment).toBe(true);
  expect(choices.map(lap=>lap.lap_number)).toEqual([1,1]);
});
