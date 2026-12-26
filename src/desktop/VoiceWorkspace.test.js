import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { VoiceWorkspace } from './VoiceWorkspace';

jest.mock('../components/SpotterPanel', () => () => <div>actual-spotter-panel</div>);
jest.mock('../components/PitWall', () => ({ speak, textOnly, onSpeakChange }) => <div>actual-pit-wall-panel
  <button onClick={() => onSpeakChange(!speak)}>wall-voice {String(speak)} {String(textOnly)}</button></div>);
jest.mock('./RuntimePreview', () => ({ AudioPreferences: () => <div>shared-audio-preferences</div> }));

function runtime(available) {
  return { controls: { armed: false, speak: true, mode: 'measured', volume: 80 }, speech: { available, verified: false }, change: jest.fn(),
    host: { phase: 'idle', status: { connected: false }, spotter: {}, audioOutput: {}, wallPreferences: {} } };
}

test('failed playback stays visible and the recovery action uses the existing output test',()=>{
 const fixture=runtime(false);
 fixture.host.audioOutput.recoveryRequired=true;
 fixture.host.testOutput=jest.fn();
 render(<VoiceWorkspace runtime={fixture}/>);
 expect(screen.getByRole('alert',{name:'음성 재생 복구 필요'})).toHaveTextContent('음성 재생이 정상적으로 시작되지 않았습니다');
 fireEvent.click(screen.getByRole('button',{name:'출력 복구·테스트'}));
 expect(fixture.host.testOutput).toHaveBeenCalledTimes(1);
});

test('without speech API the voice page hides microphone and AI modes while preserving the actual radio controls', () => {
  render(<VoiceWorkspace runtime={runtime(false)} />);
  expect(screen.queryByRole('button', { name: '마이크 준비' })).not.toBeInTheDocument();
  expect(screen.queryByRole('group', { name: '음성 답변 방식' })).not.toBeInTheDocument();
  expect(screen.getByText('actual-spotter-panel')).toBeInTheDocument(); expect(screen.getByText('actual-pit-wall-panel')).toBeInTheDocument();
});

test('configured voice exposes the real microphone and push-to-talk controls without requiring a cloud call', () => {
  render(<VoiceWorkspace runtime={runtime(true)} />);
  expect(screen.getByRole('button', { name: '마이크 준비' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '녹음 시작' })).toBeDisabled();
  expect(screen.getByRole('radio', { name: 'AI 원인 분석' })).toBeInTheDocument();
});

test('radio-page mapping button sits between speech recognition and radio settings and works while speech is off',async()=>{
 const fixture=runtime(false);
 fixture.host.localRadio={enabled:false,phase:'idle',setSettingsOpen:jest.fn(),prepare:jest.fn()};
 global.fetch=jest.fn(async url=>({ok:true,json:async()=>url.includes('/mappings/history')
  ?{notes:[],stats:{unresolved:0,resolved_by_mapping:0,revision:0},next_cursor:null}:{revision:0,mappings:[]}}));
 const view=render(<VoiceWorkspace runtime={fixture}/>);
 const speech=screen.getByRole('button',{name:'음성 인식',exact:true});
 const mapping=screen.getByRole('button',{name:'단어 매핑',exact:true});
 expect(speech.nextElementSibling).toBe(mapping);
 expect(mapping.nextElementSibling).toBe(screen.getByRole('button',{name:'무전 버튼 설정',exact:true}));
 fireEvent.click(mapping);
 expect(await screen.findByRole('dialog',{name:'단어 매핑'})).toBeInTheDocument();
 await waitFor(()=>expect(screen.getByText('등록한 매핑 0개')).toBeInTheDocument());
 expect(fixture.host.localRadio.prepare).not.toHaveBeenCalled();
 expect(fixture.host.localRadio.setSettingsOpen).not.toHaveBeenCalled();
 view.unmount();delete global.fetch;
});

test('Google answers and pit wall reports have separate voice switches', () => {
  const fixture = runtime(true);
  Object.assign(fixture.controls, { speak: false, wallSpeak: true, muted: false });
  const { rerender } = render(<VoiceWorkspace runtime={fixture} />);
  const answers = screen.getByRole('switch', { name: 'Google 질문 답변을 음성으로 듣기' });
  expect(answers).not.toBeChecked();
  fireEvent.click(answers);
  expect(fixture.change).toHaveBeenLastCalledWith('speak', true);
  fireEvent.click(screen.getByRole('button', { name: 'wall-voice true false' }));
  expect(fixture.change).toHaveBeenLastCalledWith('wallSpeak', false);
  rerender(<VoiceWorkspace runtime={{ ...fixture, controls: { ...fixture.controls, speak: true, wallSpeak: false } }} />);
  expect(screen.getByRole('switch', { name: 'Google 질문 답변을 음성으로 듣기' })).toBeChecked();
  expect(screen.getByRole('button', { name: 'wall-voice false true' })).toBeInTheDocument();
});

test('the pit wall voice switch stays reachable without a speech API', () => {
  const fixture = runtime(false);
  render(<VoiceWorkspace runtime={fixture} />);
  fireEvent.click(screen.getByRole('button', { name: /^wall-voice true/ }));
  expect(fixture.change).toHaveBeenCalledWith('wallSpeak', false);
});
