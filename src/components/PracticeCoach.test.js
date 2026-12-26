import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import PracticeCoach from './PracticeCoach';

const coach = {
  ranked_focuses: [
    { root_cause: 'DRIVER_VARIANCE', root_cause_label: '랩마다 다른 입력', affected_corners: ['3번 코너'], total_observed_loss_s: 0.4, action: '같은 지점에서 제동하세요.' },
    { root_cause: 'THROTTLE_RETURN_LATE', root_cause_label: '풀스로틀 복귀 지연', affected_corners: ['5번 코너', '9번 코너'], total_observed_loss_s: 0.31, estimated_recovery_s: [0.1, 0.2], action: '탈출에서 더 일찍 풀스로틀로 가세요.', success_criteria: ['풀스로틀 지점 3m 앞당기기'] },
  ],
};
const active = {
  id: 'task1', title: '풀스로틀 복귀 지연', action: '탈출에서 더 일찍 풀스로틀로 가세요.', source_file: 'a.ibt',
  corners: [{ label: '5번 코너' }],
};

afterEach(() => { delete global.fetch; jest.useRealTimers(); });

test.each([true, false])('a stalled practice command expires without retry or a late summary change (start %s)', async start => {
  jest.useFakeTimers();
  let finish;
  const onPracticeChange = jest.fn();
  global.fetch = jest.fn((url, options) => options?.method === 'POST'
    ? new Promise(resolve => { finish = resolve; })
    : Promise.resolve({ ok: true, json: async () => ({ active: false }) }));
  const view = render(<PracticeCoach apiBase="" filename="a.ibt" practice={start ? null : { active }}
    coach={coach} onPracticeChange={onPracticeChange} />);
  const button = screen.getByText(start ? '이 과제로 연습 시작' : '연습 종료로 기록');
  fireEvent.click(button);
  expect(button).toBeDisabled();
  await act(async () => { jest.advanceTimersByTime(8000); });
  const commands = () => global.fetch.mock.calls.filter(([, options]) => options?.method === 'POST');
  expect(button).toBeEnabled();
  expect(commands()[0][1].signal.aborted).toBe(true);
  expect(screen.getByText(/과제 변경 여부를 확인하지 못했습니다/)).toBeInTheDocument();
  expect(commands()).toHaveLength(1);
  const late = finish;
  fireEvent.click(button);
  await act(async () => { late({ ok: true, json: async () => ({ practice: { active }, history: {} }) }); });
  expect(button).toBeDisabled();
  expect(onPracticeChange).not.toHaveBeenCalled();
  view.unmount();
  expect(commands()[1][1].signal.aborted).toBe(true);
});

test('a stalled JSON body keeps the original command deadline and cannot undo a later result', async () => {
  jest.useFakeTimers();
  const onPracticeChange = jest.fn();
  let finish;
  const first = { ok: true, json: () => new Promise(resolve => { finish = resolve; }) };
  const practice = { active, check: null, history: { by_cause: [] } };
  global.fetch = jest.fn().mockResolvedValueOnce(first).mockResolvedValueOnce({ ok: true,
    json: async () => ({ practice }) }).mockResolvedValue({ ok: true, json: async () => ({ active: false }) });
  const view = render(<PracticeCoach apiBase="" filename="a.ibt" practice={null}
    coach={coach} onPracticeChange={onPracticeChange} />);
  const start = screen.getByText('이 과제로 연습 시작');
  fireEvent.click(start);
  await act(async () => {});
  expect(finish).toBeDefined();
  await act(async () => { jest.advanceTimersByTime(7999); });
  expect(start).toBeDisabled();
  await act(async () => { jest.advanceTimersByTime(1); });
  expect(start).toBeEnabled();
  await act(async () => { fireEvent.click(start); });
  expect(onPracticeChange).toHaveBeenCalledWith(practice);
  await act(async () => { finish({ practice: { active: null } }); });
  expect(onPracticeChange).toHaveBeenCalledTimes(1);
  expect(screen.getByText('연습 종료로 기록')).toBeEnabled();
  expect(screen.queryByText(/과제 변경 여부를 확인하지 못했습니다/)).toBeNull();
  view.unmount();
});

test.each([true, false])('a late start from the previous file cannot replace the new task or its error (ok %s)', async ok => {
  let complete;
  const onPracticeChange = jest.fn();
  const props = { apiBase: '', coach, onPracticeChange };
  global.fetch = jest.fn((url, options) => options?.method === 'POST'
    ? new Promise(resolve => { complete = resolve; })
    : Promise.resolve({ ok: true, json: async () => ({ active: false }) }));
  const { rerender } = render(<PracticeCoach {...props} filename="a.ibt" practice={null} />);
  fireEvent.click(screen.getByText('이 과제로 연습 시작'));
  const current = { active: { ...active, id: 'new', title: '두 번째 과제' } };
  rerender(<PracticeCoach {...props} filename="b.ibt" practice={current} />);
  expect(global.fetch.mock.calls[0][1].signal.aborted).toBe(true);
  expect(screen.getByText('연습 종료로 기록')).toBeEnabled();
  await act(async () => { complete({ ok, json: async () => ({ practice: { active }, detail: '이전 오류' }) }); });
  expect(screen.getByText(/두 번째 과제/)).toBeInTheDocument();
  expect(screen.queryByText('이전 오류')).not.toBeInTheDocument();
  expect(onPracticeChange).not.toHaveBeenCalled();
});

test('suggests a concrete focus first and starts it', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ practice: { active, check: { status: 'WAITING', summary: '이 주행에서 정한 과제입니다.', corners: [] }, history: { by_cause: [] } } }) });
  render(<PracticeCoach apiBase="http://api" filename="a.ibt" practice={{ active: null, check: null, history: { by_cause: [] } }} coach={coach} />);
  expect(screen.getByText(/오늘의 한 가지: 풀스로틀 복귀 지연/)).toBeInTheDocument();
  expect(screen.getByText(/① 5번 코너, ② 9번 코너에서 합쳐 0.31초/)).toBeInTheDocument();
  fireEvent.click(screen.getByText('이 과제로 연습 시작'));
  await waitFor(() => expect(screen.getByText(/진행 중인 과제/)).toBeInTheDocument());
  const [url, options] = global.fetch.mock.calls[0];
  expect(url).toBe('http://api/api/practice/start');
  expect(JSON.parse(options.body)).toEqual({ filename: 'a.ibt', focus_index: 1 });
  expect(screen.getByText('다음 주행 대기')).toBeInTheDocument();
});

test('shows the check of the next run with corner rows', () => {
  const check = {
    status: 'ACHIEVED', summary: '입력을 바꿨고 그 코너들이 빨라졌습니다. 과제를 해냈습니다.',
    target: { label: '풀스로틀 지점', unit: 'm', goal: 3, sign: -1 },
    corners: [{ label: '5번 코너', matched: true, input_change: -6, input_done: true, time_before_s: 10.1, time_after_s: 9.9, gain_s: 0.2 }],
  };
  render(<PracticeCoach apiBase="" filename="b.ibt" practice={{ active, check, history: { by_cause: [] } }} coach={coach} />);
  expect(screen.getByText('개선 확인')).toBeInTheDocument();
  expect(screen.getByTestId('practice-summary')).toHaveTextContent('과제를 해냈습니다');
  expect(screen.getByText(/풀스로틀 지점 -6.0 m/)).toBeInTheDocument();
  expect(screen.getByText(/0.200초 빨라짐/)).toBeInTheDocument();
});

test('closing a task returns to the suggestion and keeps the history', async () => {
  const history = { by_cause: [{ root_cause: 'THROTTLE_RETURN_LATE', title: '풀스로틀 복귀 지연', tried: 1, done: 1, gain_s: 0.2 }] };
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ task: {}, history }) });
  render(<PracticeCoach apiBase="" filename="b.ibt" practice={{ active, check: null, history: { by_cause: [] } }} coach={coach} />);
  fireEvent.click(screen.getByText('연습 종료로 기록'));
  await waitFor(() => expect(screen.getByText(/오늘의 한 가지/)).toBeInTheDocument());
  expect(global.fetch.mock.calls[0][0]).toBe('/api/practice/task1/close');
  expect(screen.getByTestId('practice-history-THROTTLE_RETURN_LATE')).toHaveTextContent('종료 1 · 개선 확인 0 · 확인된 시간 0.20초');
});

test('notifies its desktop parent after successful start and close so the summary stays synchronized', async () => {
  const onPracticeChange = jest.fn();
  const started = { active, check: null, history: { by_cause: [] } };
  const history = { by_cause: [{ root_cause: 'THROTTLE_RETURN_LATE', title: '풀스로틀 복귀 지연', tried: 1, done: 1, gain_s: 0 }] };
  global.fetch = jest.fn(async (url) => ({ ok: true, json: async () => url.endsWith('/start') ? { practice: started } : url.endsWith('/close') ? { history } : {} }));
  render(<PracticeCoach apiBase="" filename="a.ibt" practice={{ active: null, history: { by_cause: [] } }} coach={coach} onPracticeChange={onPracticeChange} />);
  fireEvent.click(screen.getByText('이 과제로 연습 시작'));
  await waitFor(() => expect(onPracticeChange).toHaveBeenCalledWith(started));
  fireEvent.click(screen.getByText('연습 종료로 기록'));
  await waitFor(() => expect(onPracticeChange).toHaveBeenLastCalledWith({ active: null, check: null, history }));
});

test.each([
  [false, 'html'], [true, 'empty'], [true, 'null'], [false, 'detail'], [true, 'array'], [true, 'string'], [true, 'unknown'], [true, 'missing'],
])('a malformed practice reply stays local and shows a Korean recovery message (%s %s)', async (ok, kind) => {
  const onPracticeChange = jest.fn();
  global.fetch = jest.fn(async () => ({ ok, json: async () => {
    if (kind === 'html' || kind === 'empty') throw new SyntaxError('Unexpected token <private response>');
    return { detail: { detail: [{ msg: 'private response' }] }, null: null, array: [], string: 'private response',
      unknown: {}, missing: { practice: {} } }[kind];
  } }));
  render(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={coach} onPracticeChange={onPracticeChange} />);
  const button = screen.getByText('이 과제로 연습 시작');
  fireEvent.click(button);
  expect(await screen.findByText('처리 결과를 확인하지 못했습니다. 다시 시도하기 전에 현재 상태를 확인해 주세요.')).toBeInTheDocument();
  expect(screen.queryByText(/private response|object Object/)).not.toBeInTheDocument();
  expect(button).toBeEnabled();
  expect(global.fetch).toHaveBeenCalledTimes(1);
  expect(onPracticeChange).not.toHaveBeenCalled();
});

test('validation errors tell the driver the command was rejected without disclosing response details', async () => {
  const onPracticeChange = jest.fn();
  global.fetch = jest.fn(async () => ({
    ok: false, status: 422, json: async () => ({ detail: [{ msg: 'private response', input: 'private filename' }] }),
  }));
  render(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={coach} onPracticeChange={onPracticeChange} />);
  fireEvent.click(screen.getByText('이 과제로 연습 시작'));
  expect(await screen.findByText('요청 형식이 맞지 않아 처리하지 못했습니다. 현재 주행 파일과 과제를 다시 확인해 주세요.')).toBeInTheDocument();
  expect(onPracticeChange).not.toHaveBeenCalled();
  expect(document.body.textContent).not.toContain('private');
  expect(global.fetch).toHaveBeenCalledTimes(1);
});

test('a rejected practice start does not change the parent summary', async () => {
  const onPracticeChange = jest.fn();
  global.fetch = jest.fn(async () => ({ ok: false, json: async () => ({ detail: '분석한 파일을 다시 확인하세요.' }) }));
  render(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={coach} onPracticeChange={onPracticeChange} />);
  fireEvent.click(screen.getByText('이 과제로 연습 시작'));
  expect(await screen.findByText('분석한 파일을 다시 확인하세요.')).toBeInTheDocument();
  expect(onPracticeChange).not.toHaveBeenCalled();
});

test('says so when there is nothing to work on', () => {
  render(<PracticeCoach apiBase="" filename="b.ibt" practice={null} coach={{ ranked_focuses: [] }} />);
  expect(screen.getByText(/고칠 만한 반복 손실을 찾지 못했습니다/)).toBeInTheDocument();
});

test('a finished task can show a later verification without becoming active again', () => {
  render(<PracticeCoach apiBase="" filename="later.ibt" practice={{ active: null, followups: [
    { task_id: 'old', title: 'ABS 개입 줄이기', check: { status: 'UNVERIFIED', summary: '효과 확인이 필요합니다.', reasons: ['연료량: 조건 차이'] } },
  ], history: { by_cause: [] } }} coach={coach} />);
  expect(screen.getByTestId('practice-followup')).toHaveTextContent('종료한 과제 재확인: ABS 개입 줄이기');
  expect(screen.getByTestId('practice-followup')).toHaveTextContent('연료량: 조건 차이');
  expect(screen.queryByText(/진행 중인 과제/)).not.toBeInTheDocument();
});

test('shows the server reason when a start is refused', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: false, json: async () => ({ detail: '분석 중인 파일과 다릅니다.' }) });
  render(<PracticeCoach apiBase="" filename="b.ibt" practice={null} coach={coach} />);
  fireEvent.click(screen.getByText('이 과제로 연습 시작'));
  expect(await screen.findByText('분석 중인 파일과 다릅니다.')).toBeInTheDocument();
});

test('shows where the focus corners are when the lap has GPS', () => {
  const path = Array.from({ length: 200 }, (_, i) => {
    const angle = (i / 200) * Math.PI * 2;
    return { lat: 40 + Math.sin(angle) * 0.004, lon: -80 + Math.cos(angle) * 0.005, distance_pct: i / 200, brake: i % 50 < 5 ? 0.6 : 0, throttle: i % 50 < 10 ? 0.4 : 1 };
  });
  const visualizations = { track_path: path, markers: [
    { label: '5번 코너', entry_pct: 0.2, apex_pct: 0.22, exit_pct: 0.25 },
    { label: '9번 코너', entry_pct: 0.6, apex_pct: 0.62, exit_pct: 0.65 },
  ] };
  render(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={coach} visualizations={visualizations} trackLength={4000} />);
  expect(screen.getByTestId('focus-mini-map')).toBeInTheDocument();
  expect(screen.getByLabelText('5번 코너 확대')).toBeInTheDocument();
  fireEvent.click(screen.getByText('2'));
  expect(screen.getByLabelText('9번 코너 확대')).toBeInTheDocument();
});

test('draws no map without GPS', () => {
  const visualizations = { track_path: [{ lat: null, lon: null, distance_pct: 0.1 }], markers: [{ label: '5번 코너', entry_pct: 0.2, apex_pct: 0.22, exit_pct: 0.25 }] };
  render(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={coach} visualizations={visualizations} trackLength={4000} />);
  expect(screen.queryByTestId('focus-mini-map')).toBeNull();
});

test('draws the picked focus corner as a graph from this run', async () => {
  const measured = [{ id: 'C5', label: '5번 코너', entry_pct: 0.2, apex_pct: 0.21, exit_pct: 0.22,
    target: { full_throttle_pct: 0.216 }, reference: { full_throttle_pct: 0.213 } }];
  const load = jest.fn((a, b) => Promise.resolve([{ distance_pct: a, target_speed_kph: 100, reference_speed_kph: 101 }, { distance_pct: b, target_speed_kph: 140, reference_speed_kph: 141 }]));
  render(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={coach} corners={measured} loadWindow={load} trackLength={4000} />);
  expect(await screen.findByTestId('practice-graph')).toHaveTextContent('① 5번 코너: 이번 랩과 기준 랩 비교');
  expect(await screen.findByText(/늦게 열었습니다. ← 오늘의 과제/)).toBeInTheDocument();
});

test('a focus measured against Garage61 is drawn and labelled against the fast laps', async () => {
  const g61Coach = { ranked_focuses: [{ ...coach.ranked_focuses[1], source: 'GARAGE61_REFERENCE_CONSENSUS', affected_corners: ['5번 코너'] }] };
  const own = [{ id: 'C5', label: '5번 코너', entry_pct: 0.2, apex_pct: 0.21, exit_pct: 0.22, target: { full_throttle_pct: 0.216 }, reference: { full_throttle_pct: 0.215 } }];
  const fast = [{ ...own[0], reference: { full_throttle_pct: 0.212 } }];
  const local = jest.fn(() => Promise.resolve([]));
  const external = jest.fn((a, b) => Promise.resolve([{ distance_pct: a, target_speed_kph: 100, reference_speed_kph: 104 }, { distance_pct: b, target_speed_kph: 140, reference_speed_kph: 143 }]));
  render(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={g61Coach} corners={own} loadWindow={local} trackLength={4000}
    referenceLabel="내 기준 랩 7" externalCorners={fast} externalLoadWindow={external} externalLabel="Garage61 조건 가중 종합 기준 · 5랩" />);
  expect(screen.getByTestId('practice-reference')).toHaveTextContent('손실 기준: Garage61 조건 가중 종합 기준 · 5랩');
  await waitFor(() => expect(external).toHaveBeenCalled());
  expect(local).not.toHaveBeenCalled();
  expect(await screen.findByText(/풀스로틀: 기준보다 16m 늦게 열었습니다/)).toBeInTheDocument();   // .216 against the fast laps' .212
});

const mine = { ...coach.ranked_focuses[1], source: 'PERSONAL_LAP_COMPARISON' };
const fastFocus = { ...coach.ranked_focuses[1], root_cause: 'BRAKE_RELEASE_LATE', root_cause_label: '브레이크 릴리즈 지연', source: 'GARAGE61_REFERENCE_CONSENSUS' };

test('the driver picks whether the focus is measured on own laps or the Garage61 fast laps', async () => {
  window.localStorage.clear();
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => ({ practice: { active, check: null, history: { by_cause: [] } } }) });
  render(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={coach} referenceLabel="내 기준 랩 7" externalLabel="Garage61 종합 기준"
    focusSets={{ PERSONAL: [mine], GARAGE61: [fastFocus] }} />);
  // Garage61 first when this analysis has it
  expect(screen.getByText(/오늘의 한 가지: 브레이크 릴리즈 지연/)).toBeInTheDocument();
  expect(screen.getByTestId('practice-reference')).toHaveTextContent('손실 기준: Garage61 종합 기준');
  fireEvent.click(screen.getByRole('button', { name: '내 주행' }));
  expect(screen.getByText(/오늘의 한 가지: 풀스로틀 복귀 지연/)).toBeInTheDocument();
  expect(screen.getByTestId('practice-reference')).toHaveTextContent('손실 기준: 내 기준 랩 7');
  expect(window.localStorage.getItem('iracing.practice.source.iracing')).toBe('PERSONAL');
  fireEvent.click(screen.getByText('이 과제로 연습 시작'));
  await waitFor(() => expect(global.fetch).toHaveBeenCalled());
  expect(JSON.parse(global.fetch.mock.calls[0][1].body)).toEqual({ filename: 'a.ibt', focus_index: 0, source: 'PERSONAL' });
});

test('picking Garage61 without it in the analysis offers to analyse again, or says what is missing', () => {
  window.localStorage.clear();
  window.localStorage.setItem('iracing.practice.source', 'GARAGE61');
  const again = jest.fn();
  const { rerender } = render(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={coach}
    focusSets={{ PERSONAL: [mine], GARAGE61: [] }} garage61Available onUseGarage61={again} />);
  expect(screen.queryByText(/오늘의 한 가지/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('Garage61 기준으로 다시 분석'));
  expect(again).toHaveBeenCalled();
  rerender(<PracticeCoach apiBase="" filename="a.ibt" practice={null} coach={coach} focusSets={{ PERSONAL: [mine], GARAGE61: [] }} />);
  expect(screen.getByTestId('practice-garage61-missing')).toHaveTextContent('Garage61 기준 랩이 없습니다');
  window.localStorage.clear();
});
