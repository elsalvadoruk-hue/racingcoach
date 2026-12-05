import React from 'react';
import { render, screen } from '@testing-library/react';
import DrivingLearning from './DrivingLearning';

test('automatic coaching shows comparison progress without a task selector', () => {
  const learning = { state:'CONFIRMED', automatic_focus:{window:'C1',action:'release_earlier'},
    assessment:{state:'OBSERVING',members:['C1'],compared_passes:1} };
  const { rerender } = render(<DrivingLearning learning={learning} />);
  expect(screen.getByText(/주행 중 과제를 선택할 필요가 없습니다/)).toBeVisible();
  expect(screen.getByRole('status')).toHaveTextContent('1/3회');
  rerender(<DrivingLearning learning={{...learning,assessment:{...learning.assessment,state:'CONDITIONS_CHANGED'}}} />);
  expect(screen.getByRole('status')).toHaveTextContent('주행 조건이 달라');
  rerender(<DrivingLearning learning={learning} connected={false} />);
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
});
import { readAlerts, alertGroups, voiceEventAllowed } from '../lib/voiceAlerts';

test('learning and unsupported records explain withholding without inventing a result',()=>{
  const view=render(<DrivingLearning learning={{state:'LEARNING',observations:12,eligible:0,rejections:{INPUT_MISSING:2}}} />);
  expect(screen.getByText('반복 비교를 모으고 있습니다')).toBeInTheDocument();
  expect(screen.getByText('저장 구간 12회 · 주변 차량까지 확인된 구간 0회')).toBeInTheDocument();
  expect(screen.getByText('필수 채널 없음 · 2회')).toBeInTheDocument();
  view.rerender(<DrivingLearning learning={{state:'UNSUPPORTED'}} />);
  expect(screen.getByText('이 기록은 필요한 채널이 부족합니다')).toBeInTheDocument();
});

test('all four result kinds show support and observed effect',()=>{
  const common={state:'CONFIRMED',window:'window',members:['C1'],pairs:6,validation_pairs:3,gain_s:.24};
  render(<DrivingLearning learning={{state:'CONFIRMED',observations:16,eligible:16,
    technique:[{...common,text:'제동 해제 반복 이득'}],settings:[{...common,text:'ABS 관측 비교'}],
    chains:[{...common,members:['C1','C2'],text:'연결 구간 반복 이득'}],impacts:[{...common,text:'충격 비교',kerb_verified:false}]}} />);
  expect(screen.getByText('C1 → C2')).toBeInTheDocument();
  expect(screen.getByText('ABS 관측 비교')).toBeInTheDocument();
  expect(screen.getAllByText(/관측 이득 0.24초/)).toHaveLength(4);
  expect(screen.getByText(/연석 여부 미확인/)).toBeInTheDocument();
});

test('stale live result disappears when disconnected',()=>{
  render(<DrivingLearning connected={false} learning={{state:'CONFIRMED',technique:[{text:'stale advice'}]}} />);
  expect(screen.queryByText('stale advice')).not.toBeInTheDocument();
  expect(screen.getByText('주행 대기')).toBeInTheDocument();
});

test('new categories have per-game defaults, migrate and filter held events',()=>{
  for(const key of ['learned_technique','learned_chain','learned_impact']) {
    expect(readAlerts('pitwall','iracing',{level:'all'})[key]).toBe(true);
    expect(readAlerts('pitwall','iracing',{level:'all',alerts:{[key]:false}})[key]).toBe(false);
    expect(readAlerts('pitwall','lmu',{level:'all'})[key]).toBeUndefined();
    expect(voiceEventAllowed({key},{},{[key]:false})).toBe(false);
  }
  expect(alertGroups('pitwall','iracing').flatMap(g=>g.items).filter(i=>i.id.startsWith('learned_'))).toHaveLength(3);
});

test('ordinary slip actions show measured values and connected outcome without strict learning wait',()=>{
  const learning={state:'LEARNING',slip_coaching:{automatic_enabled:true,observed_candidates:[{
    action:'throttle_later',window:'chain',members:['C1','C2'],kind:'corner',evaluation_scope:'connected_section',gain_s:.25,
    comparison_evidence:[{field:'throttle_start_m',latest:-3,reference:4},
      {field:'throttle_ramp_per_s',latest:1.5,reference:1.2},{field:'relifts',latest:0,reference:null}],
  }]}};
  const view=render(<DrivingLearning learning={learning} />);
  expect(screen.getByText('가속 시작 조금 기다리기')).toBeInTheDocument();
  expect(screen.getByText('연결 구간 전체 비교')).toBeInTheDocument();
  expect(screen.getByText('-3.00 m')).toBeInTheDocument();
  expect(screen.getByText('150.00 %p/s')).toBeInTheDocument();
  expect(screen.getByText('0 회')).toBeInTheDocument();
  expect(screen.getByText('미관측')).toBeInTheDocument();
  expect(screen.queryByText(/최소 4쌍/)).not.toBeInTheDocument();
  view.rerender(<DrivingLearning learning={learning} connected={false} />);
  expect(screen.queryByText('가속 시작 조금 기다리기')).not.toBeInTheDocument();
});

test('rate-only evidence and unknown values do not become a spoken timing action',()=>{
  render(<DrivingLearning learning={{state:'LEARNING',slip_coaching:{automatic_enabled:true,measured_comparisons:[{
    reason:'RATE_CHANGED',members:['C3'],comparison_evidence:[{field:'brake_release_rate_per_s',latest:2,reference:NaN}],
  }]}}} />);
  expect(screen.getByText('페달 조작 속도도 달라, 시점만 바꾸라는 안내는 보류합니다.')).toBeInTheDocument();
  expect(screen.getByText('200.00 %p/s')).toBeInTheDocument();
  expect(screen.getByText('미관측')).toBeInTheDocument();
  expect(screen.queryByText(/최소 4쌍/)).not.toBeInTheDocument();
  expect(screen.queryByText('브레이크 조금 일찍 풀기')).not.toBeInTheDocument();
});

test('member action followup labels the entire connected result',()=>{
  render(<DrivingLearning learning={{state:'LEARNING',assessment:{members:['C1'],evaluation_members:['C1','C2'],
    evaluation_scope:'connected_section',state:'IMPROVED',compared_passes:3,delta_s:-.3}}} />);
  expect(screen.getByRole('status')).toHaveTextContent('C1 안내 후 비교 · C1 → C2 전체 결과');
  expect(screen.getByRole('status')).toHaveTextContent('-0.30초');
});
