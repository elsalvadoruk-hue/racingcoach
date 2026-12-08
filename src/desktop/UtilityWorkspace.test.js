import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import UtilityWorkspace from './UtilityWorkspace';

let mockReferenceProps, mockVoiceReviewProps;
jest.mock('../analysis/ReferencePanel', () => ({ ExternalReferencePanel: props => { mockReferenceProps = props; return <div>real-reference-workflow</div>; } }));
jest.mock('../components/AppSettings', () => ({ __esModule: true, default: props => <div data-testid="settings-base">{props.apiBase}</div> }));
jest.mock('../components/PerformanceSettings', () => ({ __esModule: true, default: () => <div>performance-settings</div> }));
jest.mock('../components/OverlaySettings', () => ({ __esModule: true, default: props => <div data-testid="overlay-base">{props.apiBase}</div> }));
jest.mock('../components/SessionLogExport', () => ({ __esModule: true, default: () => <div>real-session-log</div> }));
jest.mock('../components/RadioAudioPrepare', () => ({ __esModule: true, default: () => <div>real-radio-prepare</div> }));
jest.mock('../components/RadioDiagnostics', () => ({ __esModule: true, default: () => <div>real-diagnostics</div> }));
jest.mock('../components/UpdateCenter', () => ({ UpdateSettings: () => <div>update-settings</div> }));
jest.mock('../components/LiveCoach', () => ({ NoteText: ({ note }) => <p>{note.text}</p>, CornerCoach: () => <div>real-corner-coach</div>,
  VoiceReview: props => { mockVoiceReviewProps = props; return <div>real-voice-review</div>; } }));
jest.mock('./RuntimePreview', () => ({ AudioPreferences: () => <div>real-audio-settings</div>, VoicePreview: () => <div>real-voice-workspace</div> }));
jest.mock('../analysis/HistoryPanels', () => ({ HistoryPanel: () => <div>real-analysis-history</div>, LongTermMemoryPanel: () => <div>real-memory-history</div> }));
jest.mock('../analysis/CoachingPanels', () => ({ PersonalizationPanel: () => <div>real-personalization</div> }));
jest.mock('../components/TrialWorkflow', () => ({ TrialHistory: () => <div>real-trial-history</div> }));

const runtime = () => ({ apiBase: 'http://localhost:24158', host: { notes: [{ id: 1, text: 'saved voice note' }], refreshNotes: jest.fn(), status: {} } });

test('production settings preserve actual native settings and all Garage61 collection actions', () => {
  const w = { refreshExternalReferences: jest.fn(), startGarage61Collection: jest.fn(), cancelGarage61Collection: jest.fn(),
    applyExternalReferences: jest.fn(), setSelectedExternalReferences: jest.fn(), toggleExternalReference: jest.fn(),
    externalReferenceStatus: { recommended_selection: ['one.csv', 'two.csv'], display_limit: 1 }, selectedExternalReferences: ['one.csv'] };
  const onNavigate = jest.fn();
  render(<UtilityWorkspace workspace="settings" runtime={runtime()} analysisWorkspace={w} onNavigate={onNavigate} />);
  expect(screen.getByTestId('settings-base')).toHaveTextContent('http://localhost:24158');
  fireEvent.click(screen.getByRole('button', {name:'오버레이 설정 열기'}));
  expect(onNavigate).toHaveBeenCalledWith('overlay');
  expect(screen.queryByRole('group', { name: /읽기 전용/ })).not.toBeInTheDocument();
  mockReferenceProps.onCollect(); mockReferenceProps.onForceCollect(); mockReferenceProps.onCancelCollect();
  mockReferenceProps.onAutoSelect(); mockReferenceProps.onApply();
  expect(w.startGarage61Collection.mock.calls).toEqual([[], [null, true]]);
  expect(w.cancelGarage61Collection).toHaveBeenCalledTimes(1); expect(w.applyExternalReferences).toHaveBeenCalledTimes(1);
  expect(w.setSelectedExternalReferences).toHaveBeenCalledWith(['one.csv']);
});

test('history keeps personalization, actual saved notes, review editing and session diagnostics together', () => {
  const w = { memoryStatus: { enabled: true }, analysis: { file: { name: 'local.ibt' }, memory: { saved: true }, laps: [], performance: { corners: [] } }, runAnalysis: jest.fn() };
  const onOpenCorner = jest.fn();
  render(<UtilityWorkspace workspace="history" runtime={runtime()} analysisWorkspace={w} onOpenCorner={onOpenCorner} />);
  for (const text of ['real-personalization', 'real-memory-history', 'real-trial-history', 'real-session-log', 'real-diagnostics', 'saved voice note', 'real-voice-review']) expect(screen.getByText(text)).toBeInTheDocument();
  expect(screen.getByText('real-voice-review')).not.toBeVisible();
  fireEvent.click(screen.getByText('대화로 남긴 코너'));
  expect(screen.getByText('real-voice-review')).toBeVisible();
  expect(screen.getByText('saved voice note')).not.toBeVisible();
  fireEvent.click(screen.getByText('음성 답변·코너 메모'));
  expect(screen.getByText('saved voice note')).toBeVisible();
  expect(screen.getByRole('button', { name: '대화 기록 새로고침' })).toBeEnabled();
  mockVoiceReviewProps.onRefresh(); mockVoiceReviewProps.onOpenCorner({ corner_id: 'C3' });
  expect(w.runAnalysis).toHaveBeenCalledWith({ includeAI: false }); expect(onOpenCorner).toHaveBeenCalledWith({ corner_id: 'C3' });
});

test('voice notes show their empty state when every saved note belongs to local recognition', () => {
  const localOnly = runtime();
  localOnly.host.notes = [{ id: 2, text: 'local question', reply: '', created_at: 1,
    context: { local_question: { total_ms: 100, result: 'data_unavailable' } } }];
  render(<UtilityWorkspace workspace="history" runtime={localOnly} />);
  fireEvent.click(screen.getByText('음성 답변·코너 메모'));
  expect(screen.getByText('아직 대화가 없습니다')).toBeVisible();
});

test('local history refresh prevents duplicate requests and displays a recoverable failure', async () => {
  const host = runtime();
  let reject;
  const pending = new Promise((resolve, fail) => { reject = fail; });
  pending.catch(() => {}); // Observe the UI without an unhandled rejection in the red implementation.
  host.host.refreshNotes.mockReturnValueOnce(pending).mockResolvedValueOnce(undefined);
  render(<UtilityWorkspace workspace="history" runtime={host} />);
  fireEvent.click(screen.getByText('로컬 음성 인식 기록', {selector:'summary span'}));
  const refresh = screen.getByRole('button', {name:'기록 새로고침', exact:true});
  fireEvent.click(refresh);
  expect(refresh).toBeDisabled();
  await act(async () => { reject(new Error('synthetic unavailable')); });
  expect(screen.getByRole('alert')).toHaveTextContent('음성 기록을 불러오지 못했습니다.');
  expect(refresh).toBeEnabled();
  await act(async () => { fireEvent.click(refresh); });
  expect(host.host.refreshNotes).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});
