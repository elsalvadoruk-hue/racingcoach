import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import RadioAudioPrepare from './RadioAudioPrepare';

const reply = (data) => Promise.resolve({ ok: true, json: () => Promise.resolve(data) });
afterEach(() => { jest.useRealTimers(); jest.restoreAllMocks(); });

test('explicit preparation follows progress and keeps polling after complete', async () => {
  jest.useFakeTimers();
  const idle = { state: 'IDLE', total: 559, ready: 40, missing: 519, characters_missing: 5000, failed: 0, message: '', spotter_voice: 'Aoede', evidence_age_s: 0 };
  const fetchMock = jest.spyOn(global, 'fetch')
    .mockImplementationOnce(() => reply(idle))
    .mockImplementationOnce(() => reply({ ...idle, state: 'RUNNING' }))
    .mockImplementationOnce(() => reply({ ...idle, state: 'RUNNING', ready: 300, missing: 259 }))
    .mockImplementation(() => reply({ ...idle, state: 'COMPLETE', ready: 559, missing: 0, characters_missing: 0 }));
  render(<RadioAudioPrepare apiBase="http://api" />);
  expect(await screen.findByText('40 / 559개 준비됨 · 남은 519개, 약 5000자')).toBeInTheDocument();
  expect(screen.getByText(/지금 고른 스포터 목소리\(Aoede\)의 음성 수입니다/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '빠진 음성 합성' }));
  expect(fetchMock).toHaveBeenLastCalledWith('http://api/api/live-coach/radio-audio/prepare', expect.objectContaining({ method: 'POST', signal: expect.anything() }));
  expect(await screen.findByRole('button', { name: '멈추기' })).toBeInTheDocument();
  await act(async () => { jest.advanceTimersByTime(1500); });
  expect(await screen.findByText(/300 \/ 559개 준비됨/)).toBeInTheDocument();
  await act(async () => { jest.advanceTimersByTime(1500); });
  await waitFor(() => expect(screen.getByRole('button', { name: '준비 완료' })).toBeDisabled());
  const calls = fetchMock.mock.calls.length;
  await act(async () => { jest.advanceTimersByTime(6000); });
  expect(fetchMock.mock.calls.length).toBeGreaterThan(calls);
});

test('mounted COMPLETE detects missing, stale and restored presence without synthesis', async () => {
  jest.useFakeTimers();
  const complete = { state: 'COMPLETE', total: 10, ready: 10, missing: 0, unchecked: 0, evidence_age_s: 1, selection_generation: 1 };
  const fetchMock = jest.spyOn(global, 'fetch')
    .mockImplementationOnce(() => reply(complete))
    .mockImplementationOnce(() => reply({ ...complete, state: 'IDLE', ready: 9, missing: 1 }))
    .mockImplementationOnce(() => reply({ ...complete, state: 'CHECKING', evidence_age_s: 16 }))
    .mockImplementation(() => reply(complete));
  render(<RadioAudioPrepare apiBase="http://api" />);
  expect(await screen.findByRole('button', { name: '준비 완료' })).toBeDisabled();
  await act(async () => { jest.advanceTimersByTime(1500); });
  expect(screen.getByRole('button', { name: '빠진 음성 합성' })).toBeEnabled();
  await act(async () => { jest.advanceTimersByTime(1500); });
  expect(screen.getByText(/파일 확인 중/)).toBeInTheDocument();
  await act(async () => { jest.advanceTimersByTime(1500); });
  expect(screen.getByRole('button', { name: '준비 완료' })).toBeDisabled();
  expect(fetchMock.mock.calls.every(([, options]) => options.method === 'GET')).toBe(true);
  expect(screen.getByText(/파일 존재 여부이며 재생·청취 확인은 별도/)).toBeInTheDocument();
});

test('single flight, unmount abort and API plus selection ownership reject late responses', async () => {
  jest.useFakeTimers();
  let finishOld;
  const old = new Promise(resolve => { finishOld = resolve; });
  const complete = { state: 'COMPLETE', total: 10, ready: 10, missing: 0, selection_generation: 2, evidence_age_s: 0 };
  const fetchMock = jest.spyOn(global, 'fetch').mockImplementationOnce(() => old).mockImplementation(() => reply(complete));
  const { rerender, unmount } = render(<RadioAudioPrepare apiBase="http://old" selectionGeneration={1} />);
  const signal = fetchMock.mock.calls[0][1].signal;
  await act(async () => { jest.advanceTimersByTime(6000); });
  expect(fetchMock).toHaveBeenCalledTimes(1);
  rerender(<RadioAudioPrepare apiBase="http://new" selectionGeneration={2} />);
  expect(signal.aborted).toBe(true);
  expect(await screen.findByRole('button', { name: '준비 완료' })).toBeDisabled();
  await act(async () => { finishOld({ ok: true, json: async () => ({ state: 'IDLE', ready: 0, total: 10, missing: 10, selection_generation: 1 }) }); });
  expect(screen.getByRole('button', { name: '준비 완료' })).toBeDisabled();
  let finishPending;
  fetchMock.mockImplementationOnce(() => new Promise(resolve => { finishPending = resolve; }));
  await act(async () => { jest.advanceTimersByTime(1500); });
  const pendingSignal = fetchMock.mock.calls[fetchMock.mock.calls.length - 1][1].signal;
  unmount(); expect(pendingSignal.aborted).toBe(true);
  await act(async () => { finishPending({ ok: true, json: async () => complete }); });
  const count = fetchMock.mock.calls.length;
  await act(async () => { jest.advanceTimersByTime(3000); });
  expect(fetchMock).toHaveBeenCalledTimes(count);
});

test('an error withdraws the all-ready label and the next poll recovers', async () => {
  jest.useFakeTimers();
  const complete = { state: 'COMPLETE', total: 1, ready: 1, missing: 0, evidence_age_s: 0 };
  jest.spyOn(global, 'fetch').mockImplementationOnce(() => reply(complete))
    .mockRejectedValueOnce(new Error('상태 조회 실패')).mockImplementation(() => reply(complete));
  render(<RadioAudioPrepare apiBase="http://api" />);
  await screen.findByRole('button', { name: '준비 완료' });
  await act(async () => { jest.advanceTimersByTime(1500); });
  expect(screen.getByRole('alert')).toHaveTextContent('상태 조회 실패');
  expect(screen.getByText(/파일 확인 중/)).toBeInTheDocument();
  await act(async () => { jest.advanceTimersByTime(1500); });
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '준비 완료' })).toBeDisabled();
});

test('a blocked poll cannot retain COMPLETE beyond its local evidence lease', async () => {
  jest.useFakeTimers();
  const complete = { state: 'COMPLETE', total: 1, ready: 1, missing: 0, evidence_age_s: 0 };
  const fetchMock = jest.spyOn(global, 'fetch').mockImplementationOnce(() => reply(complete))
    .mockImplementation(() => new Promise(() => {}));
  render(<RadioAudioPrepare apiBase="http://api" />);
  expect(await screen.findByRole('button', { name: '준비 완료' })).toBeDisabled();
  await act(async () => { jest.advanceTimersByTime(16500); });
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(screen.getByText(/파일 확인 중/)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '빠진 음성 합성' })).toBeEnabled();
});

test('shows why preparation stopped', async () => {
  jest.spyOn(global, 'fetch').mockImplementation(() => reply({ state: 'FAILED', total: 559, ready: 10, missing: 549, characters_missing: 5300, failed: 3, message: 'Google 서비스 인증·권한 또는 API 활성화 상태를 확인하세요.' }));
  render(<RadioAudioPrepare apiBase="http://api" />);
  expect(await screen.findByText('Google 서비스 인증·권한 또는 API 활성화 상태를 확인하세요.')).toBeInTheDocument();
  expect(screen.getByText(/중단됨/)).toBeInTheDocument();
});

test('stop preempts a pending status GET and ignores its late RUNNING response', async () => {
  jest.useFakeTimers();
  const running = { state: 'RUNNING', total: 559, ready: 40 };
  let finish;
  const calls = jest.spyOn(global, 'fetch').mockImplementationOnce(() => reply(running))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockImplementation(() => reply({ ...running, state: 'STOPPED' }));
  render(<RadioAudioPrepare apiBase="" />);
  await screen.findByRole('button', { name: '멈추기' });
  await act(async () => { jest.advanceTimersByTime(1500); });
  fireEvent.click(screen.getByRole('button', { name: '멈추기' }));
  await act(async () => finish(await reply(running)));
  expect(calls).toHaveBeenLastCalledWith('/api/live-coach/radio-audio/stop', expect.objectContaining({ method: 'POST' }));
  expect(calls.mock.calls[1][1].signal.aborted).toBe(true);
  expect(screen.getByText(/멈춤/)).toBeInTheDocument();
});
