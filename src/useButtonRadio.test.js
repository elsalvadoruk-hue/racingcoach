import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import RadioButtonSettings from './components/RadioButtonSettings';
import { useButtonRadio } from './useButtonRadio';

let socket;
beforeEach(()=>{
  global.WebSocket=jest.fn(()=>{socket={close:jest.fn()};return socket});
  global.fetch=jest.fn();
});
afterEach(()=>jest.restoreAllMocks());
test.each([
  [{items:['ahead_lap'],missing_data:['ahead_lap'],missing_audio:0},'data_unavailable'],
  [{items:['ahead_lap'],missing_data:[],missing_audio:1},'audio_unavailable'],
])('button cancellation preserves request and distinct cause',async(buttonRequest,reason)=>{
  fetch.mockResolvedValue({ok:true,json:async()=>({parts:[],spoken:[],missing:['unavailable'],run:'run',remaining_ms:4000,button_request:buttonRequest})});
  const delivery=jest.fn(),play=jest.fn(),onError=jest.fn();
  const {unmount}=renderHook(()=>useButtonRadio('http://fixture',true,{standby:false,play},
    {connected:true,snapshot:{run_id:'run'}},'idle',onError,delivery));
  await act(async()=>{socket.onmessage({data:JSON.stringify({ticket:'one',run:'run'})});});
  expect(delivery).toHaveBeenCalledWith(expect.objectContaining({event_id:'button:one',button_request:buttonRequest}), 'cancelled',reason);
  expect(play).not.toHaveBeenCalled(); expect(onError).toHaveBeenCalledTimes(1);
  unmount();expect(socket.close).toHaveBeenCalled();
});

const button = name => screen.getByRole('button', { name });
const binding = { code: 'key:88:0', label: 'X' };

function editButtons(rows) {
  const state = { revision: 5, rows };
  const audio = { play: jest.fn().mockResolvedValue(true) };
  const topics = [{ id: 'last', name: '지난 랩' }, { id: 'fuel', name: '남은 연료' },
    { id: 'energy_remaining', name: '에너지 잔량', game: 'lmu' }].map(t => ({ ...t, group: '레이스', ready: true }));
  global.fetch.mockImplementation(async (url, options) => {
    if (url.includes('/catalog')) return { ok: true, json: async () => ({ topics }) };
    if (url.endsWith('/preview')) return { ok: true, json: async () => ({ missing: [], parts: ['clip'], spoken: ['확인'] }) };
    if (options.method === 'POST') {
      const data = JSON.parse(options.body);
      if (data.revision !== state.revision) return { ok: false, json: async () => ({ detail: '잘못된 버전' }) };
      state.rows = data.rows;
      state.revision++;
    }
    return { ok: true, json: async () => ({ ...state }) };
  });
  render(<RadioButtonSettings apiBase="http://fixture" audio={audio} />);
  fireEvent.click(button('무전 버튼 설정'));
  return { state, audio };
}

test('moving a key in one game keeps the shared binding and does not send a question', async () => {
  const make = (id, scope, keys) => ({ id, name: id, scope, keys, enabled: true, items: ['fuel'] });
  const { state, audio } = editButtons([make('new', 'lmu', []), make('previous', 'lmu', [binding]), make('shared', 'both', [binding])]);
  fireEvent.click(await screen.findByRole('button', { name: '키 연결' }));
  fireEvent.keyDown(window, { key: 'x', keyCode: 88, code: 'KeyX' });
  fireEvent.click(await screen.findByRole('button', { name: '키 옮기고 저장' }));
  await screen.findByText('저장했습니다.');
  expect(state.rows.map(row => row.keys)).toEqual([[binding], [], [binding]]);
  expect(audio.play).not.toHaveBeenCalled();
});

test('LMU energy can be appended to a saved lap button and previewed through the pit wall', async () => {
  const { state, audio } = editButtons([{ id: 'lap', name: '랩 정보', scope: 'iracing', items: ['last'], keys: [binding], enabled: true }]);
  await screen.findByRole('button', { name: '남은 연료' });
  expect(screen.queryByText('에너지 잔량')).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('적용 게임'), { target: { value: 'lmu' } });
  fireEvent.click(button('에너지 잔량'));
  fireEvent.click(button('저장'));
  await screen.findByText('저장했습니다.');
  expect(state.rows[0]).toEqual(expect.objectContaining({ scope: 'lmu', items: ['last', 'energy_remaining'], keys: [binding] }));
  fireEvent.click(button('예시로 듣기'));
  await waitFor(() => expect(audio.play).toHaveBeenCalledWith(['clip'], 'audio/mpeg', expect.objectContaining({ channel: 'pitwall' })));
});
