import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { FileSelect } from './ExperimentPanels';
jest.mock('../components/HelpGuide',()=>({HelpHint:()=>null}));
const files=[{name:'A.ibt',valid_laps:2},{name:'B.ibt',valid_laps:2}];
beforeEach(()=>{Element.prototype.scrollIntoView=jest.fn();});
test('current search Escape closes and returns to its connected trigger',()=>{
  render(<FileSelect label="주행" value="A.ibt" files={files} onChange={jest.fn()}/>);
  const trigger=screen.getByRole('button',{name:/A.ibt/});fireEvent.click(trigger);
  const search=screen.getByRole('textbox',{name:'주행 검색'});search.focus();fireEvent.keyDown(search,{key:'Escape'});
  expect(trigger).toHaveFocus();expect(screen.queryByRole('textbox')).toBeNull();
});
test('sibling dialog and closed/unmounted popup do not steal Escape focus',()=>{
  const view=render(<><FileSelect label="주행" value="A.ibt" files={files} onChange={jest.fn()}/><div role="dialog"><input aria-label="다른 창"/></div></>);
  const trigger=screen.getByRole('button',{name:/A.ibt/});fireEvent.click(trigger);
  const sibling=screen.getByRole('textbox',{name:'다른 창'});sibling.focus();fireEvent.keyDown(sibling,{key:'Escape'});expect(sibling).toHaveFocus();
  view.unmount();const input=document.createElement('input');document.body.append(input);input.focus();fireEvent.keyDown(input,{key:'Escape'});expect(input).toHaveFocus();input.remove();
});
test('unchanged keyboard file selection remains usable',()=>{
  const onChange=jest.fn();render(<FileSelect label="주행" value="A.ibt" files={files} onChange={onChange}/>);
  fireEvent.click(screen.getByRole('button',{name:/A.ibt/}));fireEvent.click(screen.getByRole('option',{name:/B.ibt/}));expect(onChange).toHaveBeenCalledWith('B.ibt');
});
