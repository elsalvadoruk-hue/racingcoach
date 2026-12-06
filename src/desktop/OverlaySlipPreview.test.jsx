import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import OverlaySlipPreview from './OverlaySlipPreview';
import { initialConfig } from './overlayCatalog';

const capabilities = {schema_version:2,capability:'estimated_observation',comparison:{state:'waiting_connection'}};
const props = {game:'iracing',config:initialConfig(),capabilities,onChange:jest.fn()};

test('real display settings are immediately available without a demo or fetch', () => {
  const fetcher=jest.fn();
  render(<OverlaySlipPreview {...props} fetcher={fetcher}/>);
  expect(screen.getByRole('region',{name:'슬립앵글 주행 표시'})).toBeInTheDocument();
  expect(screen.queryByText(/화면 체험/)).not.toBeInTheDocument();
  expect(screen.getByRole('status')).toHaveTextContent('평소처럼 주행하면');
  expect(screen.getByRole('switch',{name:/출구 테두리/})).toBeChecked();
  fireEvent.click(screen.getByRole('switch',{name:/코너 복기 카드/}));
  expect(props.onChange).toHaveBeenLastCalledWith({border:true,card:false});
  expect(fetcher).not.toHaveBeenCalled();
  expect(screen.getByText(/최적 각도나 그립 한계는 아닙니다/)).toBeInTheDocument();
});

test('unknown or old backend cannot claim functional live settings', () => {
  const view=render(<OverlaySlipPreview {...props} capabilities={{schema_version:1}}/>);
  expect(screen.getByRole('status')).toHaveTextContent('다시 실행');
  expect(screen.getByRole('switch',{name:/코너 복기 카드/})).toBeDisabled();
  view.rerender(<OverlaySlipPreview {...props} capabilities={{...capabilities,comparison:{state:'observing'}}}/>);
  expect(screen.getByRole('status')).toHaveTextContent('주행 관측 중');
  expect(screen.getByRole('switch',{name:/코너 복기 카드/})).toBeEnabled();
  view.rerender(<OverlaySlipPreview {...props} capabilities={{...capabilities,comparison:{state:'waiting_corners'}}}/>);
  expect(screen.getByRole('status')).toHaveTextContent('저장된 주행 기록을 한 번 분석');
});

test('unsupported game and saving disable changes while retaining preferences', () => {
  const view=render(<OverlaySlipPreview {...props} game="unknown"/>);
  expect(screen.getByRole('status')).toHaveTextContent('지원하지 않는 게임');
  expect(screen.getByRole('switch',{name:/출구 테두리/})).toBeDisabled();
  view.rerender(<OverlaySlipPreview {...props} disabled/>);
  expect(screen.getByRole('switch',{name:/출구 테두리/})).toBeDisabled();
});

test('LMU uses the existing switches with the SDK body estimate explained', () => {
  const onChange=jest.fn();
  render(<OverlaySlipPreview {...props} game="lmu" onChange={onChange}/>);
  expect(screen.getByRole('switch',{name:/코너 복기 카드/})).toBeEnabled();
  expect(screen.getByText(/SDK 기준점의 차체/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('switch',{name:/출구 테두리/}));
  expect(onChange).toHaveBeenCalledWith({border:false,card:true});
});
