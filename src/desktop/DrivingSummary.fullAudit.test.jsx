import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import DrivingSummary from '../desktop/DrivingSummary';
import { activateSession, data, selectGame } from '../desktop/sessionData';
import { requestJson } from '../analysis/analysisClient';
jest.mock('../analysis/analysisClient', () => ({ requestJson: jest.fn(), API_BASE: '' }));
jest.mock('../desktop/Telemetry', () => ({ TrackMap: () => null }));
jest.mock('../components/PracticeCoach', () => () => null);
const corner = { id: 'C1', entry_pct: .1, apex_pct: .2, exit_pct: .3, target: {}, reference: {}, delta_s: .2 };
const focus = { root_cause: 'BRAKE_RELEASE_LATE', corner_id: 'C1', root_cause_label: '릴리즈 확인', action: '관측 비교', success_criteria: [], total_observed_loss_s: .2 };
const plan = { mode: 'DRIVING_FOCUS', required_valid_laps: 3, recommended_valid_laps: 6 };
const comparison = { corners: [corner], rows: [], paths: { target: [] }, practiceSummary: { options: [{ focus, corner_ids: ['C1'], next_run: plan }], next_run: plan } };
const session = filename => ({ filename, session: { track_length_m: 1000 }, defaultTarget: 2, defaultReference: 1, laps: [], corners: [corner], initialComparison: {}, external: [] });
const evidence = [];
const record = row => { evidence.push({ level: 'MOUNTED_COMPONENT_SYNTHETIC_CONTROL', ...row }); };
beforeEach(() => { selectGame('iracing'); activateSession(session('A.ibt')); requestJson.mockReset(); });
afterEach(() => selectGame('iracing'));

test.each([['iracing', 'B.ibt'], ['lmu', 'bbbbbbbbbbbbbbbbbbbbbbbb']])('an unmounted A practice validation cannot start a task for a later %s selection', async (game, filename) => {
 let finish;
 requestJson.mockImplementation((url) => url.endsWith('/comparison') ? new Promise(resolve => { finish = resolve; }) : Promise.resolve({ practice: { active: { title: 'old-task' } } }));
 const mounted = render(<DrivingSummary comparison={comparison} names={{}} analysisWorkspace={{ game: 'iracing' }} />);
 fireEvent.click(screen.getByRole('button', { name: '이 과제로 연습 시작' }));
 await waitFor(() => expect(finish).toBeDefined());
 const validationBody = JSON.parse(requestJson.mock.calls[0][1].body);
 mounted.unmount(); if (game !== 'iracing') selectGame(game); activateSession(session(filename));
 await act(async () => finish(comparison));
 const starts = requestJson.mock.calls.filter(([url]) => url === '/api/practice/start').map(([url, options]) => ({ url, body: JSON.parse(options.body) }));
 record({ control: 'old-validation-after-unmount', selectedGame: game, selectedFile: filename, validationBody, starts, currentPractice: data.practice, requiredStarts: [] });
 expect(starts).toEqual([]);
});

test('unchanged mounted practice selection starts the validated A file', async () => {
 requestJson.mockImplementation(url => Promise.resolve(url.endsWith('/comparison') ? comparison : { practice: { active: { title: 'current-task' } } }));
 const mounted = render(<DrivingSummary comparison={comparison} names={{}} analysisWorkspace={{ game: 'iracing' }} />);
 fireEvent.click(screen.getByRole('button', { name: '이 과제로 연습 시작' }));
 await waitFor(() => expect(requestJson.mock.calls.filter(([url]) => url === '/api/practice/start')).toHaveLength(1));
 const body = JSON.parse(requestJson.mock.calls.find(([url]) => url === '/api/practice/start')[1].body);
 record({ control: 'unchanged-positive', body });
 expect(body.filename).toBe('A.ibt'); mounted.unmount();
});
test.each(['same-game-switch','aba','changed-analysis'])('mounted validation cannot issue start after %s',async change=>{
 let finish;requestJson.mockImplementation(url=>url.endsWith('/comparison')?new Promise(resolve=>finish=resolve):Promise.resolve({practice:{active:{title:'old'}}}));
 const mounted=render(<DrivingSummary comparison={comparison} names={{}} analysisWorkspace={{game:'iracing'}}/>);
 fireEvent.click(screen.getByRole('button',{name:'이 과제로 연습 시작'}));await waitFor(()=>expect(finish).toBeDefined());
 if(change==='changed-analysis')activateSession({...data,analysisResult:{marker:'new'}});
 else {activateSession(session('B.ibt'));if(change==='aba')activateSession(session('A.ibt'));}
 await act(async()=>finish(comparison));expect(requestJson.mock.calls.filter(([url])=>url==='/api/practice/start')).toHaveLength(0);mounted.unmount();
});
test.each(['unmount','aba'])('practice ACK cannot publish into a new owner after %s',async change=>{
 let finish;requestJson.mockImplementation(url=>url.endsWith('/comparison')?Promise.resolve(comparison):new Promise(resolve=>finish=resolve));
 const mounted=render(<DrivingSummary comparison={comparison} names={{}} analysisWorkspace={{game:'iracing'}}/>);
 fireEvent.click(screen.getByRole('button',{name:'이 과제로 연습 시작'}));await waitFor(()=>expect(finish).toBeDefined());
 if(change==='unmount')mounted.unmount();else {activateSession(session('B.ibt'));activateSession(session('A.ibt'));}
 await act(async()=>finish({practice:{active:{title:'obsolete-ACK'}}}));expect(data.practice?.active?.title).not.toBe('obsolete-ACK');mounted.unmount();
});
test('backend 409 remains a visible refusal and does not publish practice',async()=>{
 requestJson.mockImplementation(url=>url.endsWith('/comparison')?Promise.resolve(comparison):Promise.reject(Object.assign(new Error('현재 비교가 변경되었습니다.'),{status:409})));
 const mounted=render(<DrivingSummary comparison={comparison} names={{}} analysisWorkspace={{game:'iracing'}}/>);
 fireEvent.click(screen.getByRole('button',{name:'이 과제로 연습 시작'}));expect(await screen.findByText('현재 비교가 변경되었습니다.')).toBeInTheDocument();expect(data.practice).toBeUndefined();mounted.unmount();
});
test('explicitly stale accepted analysis refuses before validation or start',async()=>{
 const mounted=render(<DrivingSummary comparison={comparison} names={{}} analysisWorkspace={{game:'iracing',analysisIsCurrent:false}}/>);
 fireEvent.click(screen.getByRole('button',{name:'이 과제로 연습 시작'}));expect(await screen.findByText('현재 비교 조건을 다시 분석한 뒤 연습을 시작해 주세요.')).toBeInTheDocument();expect(requestJson).not.toHaveBeenCalled();mounted.unmount();
});
test('a native-exclusive accepted segment cannot be validated by a shared practice request',async()=>{
 activateSession({...data,target_segment:{sample_basis:'LMU_NATIVE_LAP_DIST',range_end:'EXCLUSIVE',eligibility_authority:'NATIVE_DIAGNOSTIC_VALIDITY_UNKNOWN'},target_sample_range:[10,20]});
 const mounted=render(<DrivingSummary comparison={comparison} names={{}} analysisWorkspace={{game:'iracing'}}/>);
 fireEvent.click(screen.getByRole('button',{name:'이 과제로 연습 시작'}));expect(await screen.findByText(/네이티브·미확인 표본 구간/)).toBeInTheDocument();expect(requestJson).not.toHaveBeenCalled();mounted.unmount();
});
