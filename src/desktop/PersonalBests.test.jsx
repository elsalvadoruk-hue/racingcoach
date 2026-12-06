import React, { StrictMode } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import PersonalBests from './PersonalBests';
import { requestJson } from '../analysis/analysisClient';

jest.mock('../analysis/analysisClient', () => ({ requestJson: jest.fn() }));
const scope = 'a'.repeat(64);
const row = (number, seconds, recorded_at) => ({ event_id: `event-${number}`, lap_number: number, lap_time_ms: seconds * 1000, recorded_at });
const history = [row(4, 100.250, '2026-12-05T03:00:00Z'), row(2, 101, '2026-11-01T03:00:00Z')];
history[0].improvement_ms = 750;
const payload = { scope_id: scope, game: 'iracing', history, best: history[0], import: { status: 'COMPLETE', failed: 0 } };
const props = { game: 'iracing', filename: 'own.ibt', session: { track_name: 'Monza', car_name: 'McLaren', track_config: 'GP' } };

beforeEach(() => {
  requestJson.mockReset();
  requestJson.mockImplementation(async path => path.endsWith('/context') ? { scope_id: scope, game: 'iracing' }
    : path.includes('/library?') ? { status: 'RUNNING' } : payload);
});

test('purple record opens a dated improvement table with the fastest record at the top', async () => {
  render(<PersonalBests {...props} />);
  await screen.findByText('1:40.250');
  fireEvent.click(screen.getByRole('button', { name: '내 최고기록 갱신 이력 보기' }));
  const dialog = await screen.findByRole('dialog', { name: '내 최고기록 갱신 이력' });
  const table = within(dialog).getByRole('table', { name: '날짜별 최고기록 갱신 이력' });
  const rows = within(table).getAllByRole('row');
  expect(rows[1]).toHaveTextContent('2026/12/05');
  expect(rows[1]).toHaveTextContent('1:40.250');
  expect(rows[1]).toHaveTextContent('100.250초');
  expect(rows[1]).toHaveTextContent('−0.750초');
  expect(rows[2]).toHaveTextContent('2026/11/01');
  expect(within(dialog).getByText(/원본 IBT·DuckDB 파일을 지워도/)).toBeInTheDocument();
});

test('an unavailable date is explicit, and no lap time is made up', async () => {
  const unknown = row(1, 100, null);
  requestJson.mockImplementation(async path => path.endsWith('/context') ? { scope_id: scope, game: 'iracing' }
    : path.includes('/library?') ? {} : { ...payload, history: [unknown], best: unknown });
  render(<PersonalBests {...props} />);
  await screen.findByText('1:40.000');
  fireEvent.click(screen.getByRole('button', { name: '내 최고기록 갱신 이력 보기' }));
  expect(await screen.findByText('날짜 미확인')).toBeInTheDocument();
  expect(screen.queryByText('첫 기록')).not.toBeInTheDocument();
});

test('the course summary shows the fastest other vehicle while preserving this vehicle history', async () => {
  requestJson.mockImplementation(async path => path.endsWith('/context') ? { scope_id: scope, game: 'iracing' }
    : path.includes('/library?') ? {} : { ...payload, course_best_scope: 'SAME_CLASS', course_class: 'GT3', course_best: { lap_time_ms: 98250, car_name: 'BMW M4 GT3 EVO' } });
  render(<PersonalBests {...props} />);
  await screen.findByText('1:40.250');
  fireEvent.click(screen.getByRole('button', { name: '내 최고기록 갱신 이력 보기' }));
  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).getByRole('region', { name: '이 차량 내 최고기록' })).toHaveTextContent('1:40.250');
  const course = within(dialog).getByRole('region', { name: '코스 내 최고기록 · 같은 클래스' });
  expect(course).toHaveTextContent('1:38.250');
  expect(course).toHaveTextContent('BMW M4 GT3 EVO');
  expect(course).toHaveTextContent('GT3');
  expect(within(dialog).getByRole('table')).not.toHaveTextContent('1:38.250');
});

test('an empty course summary does not reuse the selected vehicle model', async () => {
  render(<PersonalBests {...props} />);
  await screen.findByText('1:40.250');
  fireEvent.click(screen.getByRole('button', { name: '내 최고기록 갱신 이력 보기' }));
  const course = within(await screen.findByRole('dialog')).getByRole('region', { name: '코스 내 최고기록 · 같은 클래스' });
  expect(course).toHaveTextContent('클래스 확인 필요');
  expect(course).not.toHaveTextContent('McLaren');
});

test('a previous backend without class isolation cannot display a foreign class record', async () => {
  requestJson.mockImplementation(async path => path.endsWith('/context') ? { scope_id: scope, game: 'iracing' }
    : path.includes('/library?') ? {} : { ...payload, course_best: { lap_time_ms: 80000, car_name: 'LMP2' } });
  render(<PersonalBests {...props} />);
  await screen.findByText('1:40.250');
  fireEvent.click(screen.getByRole('button', { name: '내 최고기록 갱신 이력 보기' }));
  const course = within(await screen.findByRole('dialog')).getByRole('region', { name: '코스 내 최고기록 · 같은 클래스' });
  expect(course).toHaveTextContent('클래스 확인 필요');
  expect(course).not.toHaveTextContent('LMP2');
  expect(course).not.toHaveTextContent('1:20.000');
});

test('an unclassified current car is explicitly limited to its own record', async () => {
  requestJson.mockImplementation(async path => path.endsWith('/context') ? { scope_id: scope, game: 'iracing' }
    : path.includes('/library?') ? {} : { ...payload, course_best_scope: 'SAME_CAR', course_best: { lap_time_ms: 100250, car_name: 'McLaren' } });
  render(<PersonalBests {...props} />);
  await screen.findByText('1:40.250');
  fireEvent.click(screen.getByRole('button', { name: '내 최고기록 갱신 이력 보기' }));
  const course = within(await screen.findByRole('dialog')).getByRole('region', { name: '코스 내 최고기록 · 현재 차량' });
  expect(course).toHaveTextContent('클래스 미확인 · 현재 차량만 비교');
  expect(course).toHaveTextContent('1:40.250');
});

test('switching the selected file immediately hides the previous class record', async () => {
  requestJson.mockImplementation(async path => path.endsWith('/context') ? { scope_id: scope, game: 'iracing' }
    : path.includes('/library?') ? {} : { ...payload, course_best_scope: 'SAME_CLASS', course_class: 'LMP2', course_best: { lap_time_ms: 80000, car_name: 'LMP2 car' } });
  const view = render(<PersonalBests {...props} />);
  await screen.findByText('1:40.250');
  fireEvent.click(screen.getByRole('button', { name: '내 최고기록 갱신 이력 보기' }));
  await screen.findByText('1:20.000');
  requestJson.mockImplementation(() => new Promise(() => {}));
  view.rerender(<PersonalBests {...props} filename="gt4.ibt" session={{ ...props.session, car_name:'GT4' }} />);
  expect(screen.queryByText('1:20.000')).not.toBeInTheDocument();
  expect(screen.queryByText(/LMP2 car/)).not.toBeInTheDocument();
});

test('late responses from a previous game cannot replace the new game record', async () => {
  let resolveOld;
  requestJson.mockImplementation((path, options) => {
    if (path.endsWith('/context')) return Promise.resolve({ scope_id: scope, game: JSON.parse(options.body).game });
    if (path.includes('/library?')) return Promise.resolve({});
    if (path.endsWith('game=iracing')) return new Promise(resolve => { resolveOld = resolve; });
    return Promise.resolve({ ...payload, game: 'lmu', best: row(3, 120, null), history: [] });
  });
  const view = render(<PersonalBests {...props} />);
  await waitFor(() => expect(resolveOld).toBeDefined());
  view.rerender(<PersonalBests {...props} game="lmu" filename="own.duckdb" />);
  await screen.findByText('2:00.000');
  await act(async () => { resolveOld(payload); });
  expect(screen.getByText('2:00.000')).toBeInTheDocument();
  expect(screen.queryByText('1:40.250')).not.toBeInTheDocument();
});

test('a discarded StrictMode effect starts only one shared import', async () => {
  render(<StrictMode><PersonalBests {...props} /></StrictMode>);
  await screen.findByText('1:40.250');
  expect(requestJson.mock.calls.filter(([path]) => path.includes('/library?'))).toHaveLength(1);
});

test('read errors allow retry without displaying a false best', async () => {
  requestJson.mockRejectedValue(new Error('연결 확인 필요'));
  render(<PersonalBests {...props} />);
  await screen.findByText('확인 필요');
  fireEvent.click(screen.getByRole('button', { name: '내 최고기록 갱신 이력 보기' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('연결 확인 필요');
  expect(screen.getByRole('button', { name: '기록 다시 확인' })).toBeEnabled();
});
