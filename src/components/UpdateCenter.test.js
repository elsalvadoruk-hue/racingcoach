import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import UpdateCenter, { UpdateSettings, useUpdateStatus } from './UpdateCenter';

const idleJob = { state: 'IDLE', done_bytes: 0, total_bytes: 0, files_done: 0, files_total: 0, message: '' };
const voice = (extra = {}) => ({ version: '1.4.0', total: 51982, missing: 0, obsolete_files: 0, obsolete_bytes: 0, error: '',
  scanning: false, job: idleJob, drive_url: 'https://drive.example/voice', ...extra });
const app = (extra = {}) => ({ current: '1.4.1', available: false, checking: false, checked_at: 1792477000, error: '', latest: null, mode: 'zip',
  staged: null, download: { state: 'IDLE', done: 0, total: 0, message: '' }, restart_supported: true, ...extra });
const newer = { version: '1.5.0', title: '1.5.0 — 자동 업데이트', notes: '## 변경 내용\r\n- **업데이트 창** 추가 [자세히](https://github.example/notes)\r\n1. 앱 종료', url: 'https://github.example/v1.5.0', published: '', prebuilt: true };
const reply = (data, ok = true) => Promise.resolve({ ok, json: () => Promise.resolve(data) });
const fetcherFor = (...answers) => {
  const fetcher = jest.fn();
  answers.forEach((answer) => fetcher.mockImplementationOnce(() => reply(answer)));
  fetcher.mockImplementation(() => reply(answers[answers.length - 1]));
  return fetcher;
};
const settle = () => act(async () => {});
beforeEach(() => window.localStorage.clear());

test.each(['COMPLETE', 'STOPPED', 'FAILED'])('refreshes voices once after download becomes %s', async state => {
  const changed = jest.fn(); window.addEventListener('voice-library-changed', changed);
  try {
    const fetcher = fetcherFor({ app: app(), voice: voice({ job: { state: 'RUNNING' } }) },
      { app: app(), voice: voice({ job: { state } }) });
    const { result } = renderHook(() => useUpdateStatus('/app', fetcher));
    await waitFor(() => expect(result.current.status).toBeTruthy());
    expect(changed).not.toHaveBeenCalled();
    await act(() => result.current.call());
    expect(changed).toHaveBeenCalledTimes(1);
    await act(() => result.current.call());
    expect(changed).toHaveBeenCalledTimes(1);
  } finally { window.removeEventListener('voice-library-changed', changed); }
});

test('refreshes voices when a download finishes before its first response', async () => {
  const changed = jest.fn(); window.addEventListener('voice-library-changed', changed);
  try {
    const fetcher = fetcherFor({ app: app(), voice: voice() },
      { app: app(), voice: voice({ job: { state: 'COMPLETE' } }) });
    const { result } = renderHook(() => useUpdateStatus('/app', fetcher));
    await waitFor(() => expect(result.current.status).toBeTruthy());
    await act(() => result.current.call('/voice/download', 'POST'));
    expect(changed).toHaveBeenCalledTimes(1);
  } finally { window.removeEventListener('voice-library-changed', changed); }
});

test('background update monitor follows a settings download after settings closes', async () => {
  const background = fetcherFor({ app: app(), voice: voice() },
    { app: app(), voice: voice({ job: { state: 'RUNNING' } }) });
  const settings = fetcherFor({ app: app(), voice: voice() },
    { app: app(), voice: voice({ job: { state: 'RUNNING' } }) });
  const { result: rootResult } = renderHook(() => useUpdateStatus('/app', background));
  const { result: panelResult, unmount } = renderHook(() => useUpdateStatus('/app', settings));
  await waitFor(() => expect(rootResult.current.status).toBeTruthy());
  await waitFor(() => expect(panelResult.current.status).toBeTruthy());
  await act(() => panelResult.current.call('/voice/download', 'POST'));
  unmount();
  expect(rootResult.current.status.voice.job.state).toBe('RUNNING');
  expect(background).toHaveBeenCalledTimes(2);
});

test('stays closed when the program and the voice are current', async () => {
  const fetcher = fetcherFor({ app: app(), voice: voice() });
  render(<UpdateCenter apiBase="http://api" fetcher={fetcher} />);
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('http://api/api/update', { method: 'GET' }));
  await settle();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

test('waits for the check that runs when the app starts, then opens', async () => {
  jest.useFakeTimers();
  try {
    const fetcher = fetcherFor({ app: app({ checking: true, checked_at: null }), voice: voice({ scanning: true }) },
      { app: app({ available: true, latest: newer }), voice: voice() });
    render(<UpdateCenter apiBase="http://api" fetcher={fetcher} />);
    await settle();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(1600); });
    expect(screen.getByRole('dialog')).toHaveTextContent('새 버전 v1.5.0');
  } finally { jest.useRealTimers(); }
});

test('a page that opened before the app server keeps asking until it answers', async () => {
  jest.useFakeTimers();
  try {
    const fetcher = jest.fn()
      .mockImplementationOnce(() => Promise.reject(new TypeError('Failed to fetch')))
      .mockImplementation(() => reply({ app: app({ available: true, latest: newer }), voice: voice() }));
    render(<UpdateCenter apiBase="http://api" fetcher={fetcher} />);
    await settle();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(3100); });
    expect(screen.getByRole('dialog')).toHaveTextContent('새 버전 v1.5.0');
  } finally { jest.useRealTimers(); }
});

test('a version or missing voice found while the app runs never opens the window', async () => {
  jest.useFakeTimers();
  try {
    const fetcher = fetcherFor({ app: app(), voice: voice() },
      { app: app({ available: true, latest: newer }), voice: voice({ missing: 5 }) });
    render(<UpdateCenter apiBase="http://api" fetcher={fetcher} />);
    await settle();
    await act(async () => { jest.advanceTimersByTime(600001); });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  } finally { jest.useRealTimers(); }
});

test('offers a new version with its notes, downloads it and restarts to apply', async () => {
  const fetcher = fetcherFor({ app: app({ available: true, latest: newer }), voice: voice() },
    { app: app({ available: true, latest: newer, staged: '1.5.0', download: { state: 'STAGED', done: 9, total: 9, message: '' } }), voice: voice() },
    { restarting: true });
  render(<UpdateCenter apiBase="http://api" fetcher={fetcher} />);
  expect(await screen.findByRole('dialog')).toHaveTextContent('새 버전 v1.5.0');
  const notes = screen.getByTestId('release-notes');
  expect(notes).toHaveTextContent('변경 내용업데이트 창 추가 자세히앱 종료');   // drawn, not shown as ## or **
  expect(notes.querySelector('strong')).toHaveTextContent('업데이트 창');
  expect(notes.querySelector('ul li a')).toHaveAttribute('href', 'https://github.example/notes');
  expect(notes.querySelector('ol li')).toHaveTextContent('앱 종료');
  await userEvent.click(screen.getByRole('button', { name: '업데이트 받기' }));
  expect(fetcher).toHaveBeenLastCalledWith('http://api/api/update/app/download', { method: 'POST' });
  await userEvent.click(await screen.findByRole('button', { name: '지금 다시 시작해서 적용' }));
  expect(fetcher).toHaveBeenLastCalledWith('http://api/api/update/app/restart', { method: 'POST' });
  expect(await screen.findByRole('status')).toHaveTextContent('다시 시작하는 중');
});

test('a skipped version does not open the window again', async () => {
  const status = { app: app({ available: true, latest: newer }), voice: voice() };
  const { unmount } = render(<UpdateCenter apiBase="http://api" fetcher={fetcherFor(status)} />);
  await userEvent.click(await screen.findByRole('button', { name: '이 버전 건너뛰기' }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  unmount();
  const fetcher = fetcherFor(status);
  render(<UpdateCenter apiBase="http://api" fetcher={fetcher} />);
  await waitFor(() => expect(fetcher).toHaveBeenCalled());
  await settle();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

test('missing voice opens the window with the download, the Drive link and the cleanup', async () => {
  const fetcher = fetcherFor({ app: app(), voice: voice({ missing: 120, obsolete_files: 3, obsolete_bytes: 2500000 }) });
  render(<UpdateCenter apiBase="http://api" fetcher={fetcher} />);
  expect(await screen.findByRole('dialog')).toHaveTextContent('음성 51,982개 중 120개가 없습니다.');
  expect(screen.getByRole('link', { name: 'Google Drive 음성 폴더' })).toHaveAttribute('href', 'https://drive.example/voice');
  await userEvent.click(screen.getByRole('button', { name: '빠진 음성 받기' }));
  expect(fetcher).toHaveBeenLastCalledWith('http://api/api/update/voice/download', { method: 'POST' });
  await userEvent.click(screen.getByRole('button', { name: /이전 버전 음성 정리/ }));
  expect(fetcher).toHaveBeenLastCalledWith('http://api/api/update/voice/cleanup', { method: 'POST' });
  await userEvent.click(screen.getByRole('button', { name: '나중에' }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

test('a git checkout is told to pull instead of downloading', async () => {
  render(<UpdateSettings apiBase="http://api" fetcher={fetcherFor({ app: app({ available: true, latest: newer, mode: 'git' }), voice: voice() })} />);
  expect(await screen.findByText(/Git으로 받은 폴더입니다/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '업데이트 받기' })).not.toBeInTheDocument();
});

test('voice progress is shown while downloading and can be stopped', async () => {
  jest.useFakeTimers();
  try {
    const running = { app: app(), voice: voice({ missing: 10, job: { ...idleJob, state: 'RUNNING', done_bytes: 2e6, total_bytes: 4e6, message: '음성 10개 받는 중' } }) };
    const fetcher = fetcherFor(running);
    render(<UpdateSettings apiBase="http://api" fetcher={fetcher} />);
    expect(await screen.findByText('음성 10개 받는 중 · 2 MB / 4 MB')).toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(1600); });
    expect(fetcher.mock.calls.length).toBeGreaterThanOrEqual(2);
    await act(async () => { screen.getByRole('button', { name: '멈추기' }).click(); });
    expect(fetcher).toHaveBeenLastCalledWith('http://api/api/update/voice/stop', { method: 'POST' });
  } finally { jest.useRealTimers(); }
});

test.each(['offline', 'hung'])('restart releases the dialog after 30 seconds when %s', async failure => {
  jest.useFakeTimers();
  try {
    const fetcher = jest.fn().mockImplementationOnce(() => reply({ app: app({ available: true, latest: newer, staged: '1.5.0' }), voice: voice() }))
      .mockImplementationOnce(() => reply({ restarting: true }))
      .mockImplementation(() => failure === 'offline' ? Promise.reject(new Error('offline')) : new Promise(() => {}));
    render(<UpdateCenter apiBase="" fetcher={fetcher} />);
    await settle();
    await act(async () => screen.getByRole('button', { name: '지금 다시 시작해서 적용' }).click());
    expect(screen.getByRole('button', { name: '나중에' })).toBeDisabled();
    for (let i = 0; i < 21; i++) await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByRole('button', { name: '나중에' })).toBeEnabled();
    expect(screen.getByText(failure === 'offline' ? /아직 업데이트를 적용하는 중/ : /아직 꺼지지 않았습니다/)).toBeVisible();
    expect(screen.queryByText(/창을 닫고 다시 실행/)).toBeNull();   // closing it would stop a running installation
    await act(async () => screen.getByRole('button', { name: '나중에' }).click());
    expect(screen.queryByRole('dialog')).toBeNull();
  } finally { jest.useRealTimers(); }
});

test.each([[20, ''], [45, ''], [150, ''], [45, 'while one request hangs']])('the page still follows a restart that takes %s seconds %s', async (seconds, hangs) => {
  jest.useFakeTimers();
  try {
    let asked = 0, down = false, hung = false;
    const started = { app: app({ available: true, latest: newer, staged: '1.5.0' }), voice: voice() };
    const fetcher = jest.fn((url, { method } = {}) => {
      if (method === 'POST') { down = true; return reply({ restarting: true }); }
      if (!down) return reply(started);
      asked += 1;
      if (hangs && Date.now() - began > 31000 && !hung) { hung = true; return new Promise(() => {}); }
      return Date.now() - began < seconds * 1000 ? Promise.reject(new Error('offline')) : reply({ ...started, app: app() });
    });
    const { result } = renderHook(() => useUpdateStatus('', fetcher));
    await settle();
    const began = Date.now();
    await act(() => result.current.startRestart());
    for (let i = 0; i < seconds + 6; i++) await act(async () => { jest.advanceTimersByTime(1000); });
    // Same version after the restart: this answer proves that the check was still going on.
    expect(result.current.error).toMatch(/업데이트가 적용되지 않았습니다/);
    expect(result.current.restarting).toBe(false);
    expect(asked).toBeGreaterThan((seconds - (hangs ? 10 : 0)) / 2);
  } finally { jest.useRealTimers(); }
});
