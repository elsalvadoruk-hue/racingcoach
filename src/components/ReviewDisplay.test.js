import { render, screen } from '@testing-library/react';
import { NoteText } from './LiveCoach';
import { TirePanel } from '../analysis/VehiclePanels';
import IracingManual from './IracingManual';

test.each([[null, '미확인'], [undefined, '미확인'], [-.01, '미확인'], [1.1, '미확인'], [0, '0%'], [1, '100%']])('report position %s', (distance_pct, expected) => {
  render(<NoteText note={{ created_at: 1, source: 'AUTO_REPORT', context: { snapshot: { lap_number: 3, distance_pct } } }} />);
  expect(screen.getByText(/랩 3/)).toHaveTextContent('랩 3 · 위치 ' + expected);
});

test('surface temperatures label the recorded left, middle and right channels', () => {
  render(<TirePanel tires={{ wheels: { LF: { surface_lmr_c: [60.6, 57.7, 58.7] } } }} />);
  expect(screen.getByText(/표면 온도 \(/)).toHaveTextContent('왼쪽·가운데·오른쪽');
  expect(screen.getByText('L').parentElement).toHaveTextContent('60.6°');
  expect(screen.getByText('R').parentElement).toHaveTextContent('58.7°');
});

test('automatic log chapter distinguishes Google questions and mandatory separate recognition logs', () => {
  const blocks = IracingManual({}).props.sections.flatMap(section => section.blocks);
  const offset = blocks.findIndex(block => block.h === '세션 로그 자동 보내기');
  const text = blocks[offset + 2].list.join(' ');
  expect(text).toContain('Google 마이크 질문과 답변');
  expect(text).toMatch(/로컬 음성 인식.*동의.*필수/);
  expect(text).toContain('별도 파일');
  expect(text).not.toContain('다른 기능은 모두 그대로');
});
