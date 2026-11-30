import { act, renderHook } from '@testing-library/react';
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
