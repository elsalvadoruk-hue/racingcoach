import { act, renderHook, waitFor } from '@testing-library/react';
import useLocalSpeech, { localSpeechRequest } from './useLocalSpeech';

const originalFetch = global.fetch;
const originalSocket = global.WebSocket;
let sockets;
beforeEach(() => {
  localStorage.clear();
  sockets=[];
  global.WebSocket=jest.fn(url=>{const socket={url,send:jest.fn(),close:jest.fn()};sockets.push(socket);return socket;});
  global.fetch = jest.fn(async () => ({ ok: true, json: async () => ({ ok: true }) }));
});
afterEach(() => { global.fetch = originalFetch; global.WebSocket = originalSocket; jest.useRealTimers(); });

test('network failure explains app connection and never repeats a possible command', async () => {
  global.fetch.mockRejectedValue(new TypeError('Failed to fetch'));
  await expect(localSpeechRequest('http://test', '/utterances', {text:'피트 타이어 교체'})).rejects.toThrow('앱 서버');
  expect(global.fetch).toHaveBeenCalledTimes(1);
});

test('non JSON server failure has a useful status instead of a JSON parse error', async () => {
  global.fetch.mockResolvedValue({ok:false, status:500, json:async () => { throw new SyntaxError('Unexpected token'); }});
  await expect(localSpeechRequest('http://test', '/utterances', {})).rejects.toThrow('500');
  expect(global.fetch).toHaveBeenCalledTimes(1);
});

test('request cancellation remains an AbortError and server details are preserved', async () => {
  const aborted = new DOMException('cancelled', 'AbortError');
  global.fetch.mockRejectedValueOnce(aborted);
  await expect(localSpeechRequest('http://test')).rejects.toBe(aborted);
  global.fetch.mockResolvedValueOnce({ok:false, status:409, json:async () => ({detail:'이전 질문을 처리 중입니다.'})});
  await expect(localSpeechRequest('http://test')).rejects.toThrow('이전 질문을 처리 중입니다.');
});

test('idle opens no model, microphone or network request', () => {
  const view = renderHook(() => useLocalSpeech('http://test', 'iracing', false));
  expect(view.result.current.mode).toBe('local');
  expect(view.result.current.model).toBe('sensevoice');
  expect(global.fetch).not.toHaveBeenCalled();
  expect(sockets).toHaveLength(0);
  view.unmount();
  expect(global.fetch).not.toHaveBeenCalled();
});

test('activation is explicit and shutdown releases the same owner', async () => {
  const view = renderHook(() => useLocalSpeech('http://test', 'iracing', false));
  await act(async () => view.result.current.activate());
  expect(view.result.current.active).toBe(true);
  const owner = view.result.current.owner;
  await act(async () => view.result.current.stop());
  expect(view.result.current.active).toBe(false);
  const calls = global.fetch.mock.calls;
  expect(calls[0][0]).toMatch(/activate$/);
  expect(JSON.parse(calls[0][1].body)).toEqual({ owner, model: 'sensevoice' });
  expect(calls[1][0]).toMatch(/deactivate$/);
  expect(JSON.parse(calls[1][1].body).owner).toBe(owner);
});

test('chosen model persists when the app is reopened', () => {
  const first = renderHook(() => useLocalSpeech('http://test', 'iracing', false));
  act(() => first.result.current.setModel('base'));
  first.unmount();
  const reopened = renderHook(() => useLocalSpeech('http://test', 'iracing', false));
  expect(reopened.result.current.model).toBe('base');
  expect(global.fetch).not.toHaveBeenCalled();
});

test('game changes and loss of audio ownership unload a ready model', async () => {
  const view = renderHook(({ game, standby }) => useLocalSpeech('http://test', game, standby),
    { initialProps: { game: 'iracing', standby: false } });
  await act(async () => view.result.current.activate());
  view.rerender({ game: 'lmu', standby: false });
  await waitFor(() => expect(view.result.current.active).toBe(false));
  await act(async () => view.result.current.activate());
  view.rerender({ game: 'lmu', standby: true });
  await waitFor(() => expect(view.result.current.active).toBe(false));
});

test('closing during model loading never leaves a later ready model alive', async () => {
  let ready;
  global.fetch.mockImplementationOnce(() => new Promise(resolve => { ready = resolve; }));
  const view = renderHook(() => useLocalSpeech('http://test', 'iracing', false));
  let pending;
  act(() => { pending = view.result.current.activate().catch(e => e); });
  view.unmount();
  ready({ ok: true, json: async () => ({ ok: true }) });
  const result = await pending;
  expect(result.message).toContain('취소');
  expect(global.fetch.mock.calls.filter(([url]) => url.endsWith('/deactivate'))).toHaveLength(2);
});

test('active model refreshes its lease and a lost lease clears active state', async () => {
  jest.useFakeTimers();
  const onError = jest.fn();
  const view = renderHook(() => useLocalSpeech('http://test', 'iracing', false, onError));
  await act(async () => view.result.current.activate());
  global.fetch.mockImplementation(async url => ({ ok: !url.endsWith('/heartbeat'), json: async () => ({ detail: '다시 준비' }) }));
  await act(async () => jest.advanceTimersByTime(15000));
  expect(onError).toHaveBeenCalledWith('다시 준비');
  expect(view.result.current.active).toBe(false);
});

test('a delayed heartbeat failure from the previous activation cannot stop a newly prepared microphone', async () => {
  jest.useFakeTimers();
  let failHeartbeat;
  global.fetch.mockImplementation(url => url.endsWith('/heartbeat')
    ? new Promise(resolve => { failHeartbeat = () => resolve({ok:false, status:409, json:async()=>({detail:'old lease'})}); })
    : Promise.resolve({ok:true, json:async()=>({ok:true})}));
  const onError = jest.fn();
  const view = renderHook(() => useLocalSpeech('http://test', 'iracing', false, onError));
  await act(async () => view.result.current.activate());
  act(() => jest.advanceTimersByTime(15000));
  await act(async () => view.result.current.stop());
  await act(async () => view.result.current.activate());
  const releases = global.fetch.mock.calls.filter(([url])=>url.endsWith('/deactivate')).length;
  await act(async () => failHeartbeat());
  expect(view.result.current.active).toBe(true);
  expect(onError).not.toHaveBeenCalled();
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/deactivate'))).toHaveLength(releases);
});

test('a cancelled activation response releases only its old lease after a new activation succeeds', async () => {
  let completeOld;
  let backendOwner;
  let activationCount = 0;
  global.fetch.mockImplementation((url, options) => {
    const {owner} = JSON.parse(options.body);
    if (url.endsWith('/activate')) {
      backendOwner = owner;
      if (++activationCount === 1) return new Promise(resolve => { completeOld = () => resolve({ok:true, json:async()=>({})}); });
    } else if (url.endsWith('/deactivate') && backendOwner === owner) backendOwner = null;
    return Promise.resolve({ok:true, json:async()=>({})});
  });
  const view = renderHook(() => useLocalSpeech('http://test', 'iracing', false));
  let old;
  act(() => { old = view.result.current.activate().catch(error=>error); });
  await act(async () => view.result.current.stop());
  await act(async () => view.result.current.activate());
  const newOwner = view.result.current.owner;
  await act(async () => { completeOld(); await old; });
  expect(view.result.current.active).toBe(true);
  expect(backendOwner).toBe(newOwner);
  expect((await old).message).toContain('취소');
});

test('new preparation waits for the previous release to reach the backend', async () => {
  let release;
  global.fetch.mockImplementation(url => url.endsWith('/deactivate')
    ? new Promise(resolve => { release = () => resolve({ok:true, json:async()=>({})}); })
    : Promise.resolve({ok:true, json:async()=>({})}));
  const view = renderHook(() => useLocalSpeech('http://test', 'iracing', false));
  await act(async () => view.result.current.activate());
  let stopping, activating;
  act(() => { stopping = view.result.current.stop(); activating = view.result.current.activate(); });
  await act(async () => {});
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/activate'))).toHaveLength(1);
  await act(async () => { release(); await stopping; await activating; });
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/activate'))).toHaveLength(2);
  expect(view.result.current.active).toBe(true);
});

test('server lease challenges are answered even when browser interval callbacks have not run for a minute', async () => {
  jest.useFakeTimers();
  const view=renderHook(()=>useLocalSpeech('http://test','iracing',false));
  await act(async()=>view.result.current.activate());
  const socket=sockets[0];
  act(()=>socket.onopen());
  expect(JSON.parse(socket.send.mock.calls[0][0])).toEqual({owner:view.result.current.owner});
  const first='a'.repeat(24),second='b'.repeat(24);
  act(()=>socket.onmessage({data:JSON.stringify({lease:first})}));
  jest.setSystemTime(Date.now()+60000);
  act(()=>socket.onmessage({data:JSON.stringify({lease:second})}));
  expect(JSON.parse(socket.send.mock.calls.at(-1)[0])).toEqual({lease:second});
  expect(view.result.current.active).toBe(true);
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/heartbeat'))).toHaveLength(0);
  view.unmount();
  expect(socket.close).toHaveBeenCalled();
});

test('recent socket challenges avoid duplicate HTTP refresh and a closed socket falls back once per interval', async () => {
  jest.useFakeTimers();
  const view=renderHook(()=>useLocalSpeech('http://test','iracing',false));
  await act(async()=>view.result.current.activate());
  act(()=>sockets[0].onmessage({data:JSON.stringify({lease:'a'.repeat(24)})}));
  await act(async()=>jest.advanceTimersByTime(15000));
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/heartbeat'))).toHaveLength(0);
  act(()=>sockets[0].onclose());
  await act(async()=>jest.advanceTimersByTime(15000));
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/heartbeat'))).toHaveLength(1);
  expect(view.result.current.active).toBe(true);
});

test('old socket errors and challenges never affect a replacement lease', async () => {
  const onError=jest.fn();
  const view=renderHook(()=>useLocalSpeech('http://test','iracing',false,onError));
  await act(async()=>view.result.current.activate());
  const old=sockets[0];
  await act(async()=>view.result.current.stop());
  await act(async()=>view.result.current.activate());
  act(()=>{
    old.onmessage({data:JSON.stringify({error:'previous lease'})});
    old.onmessage({data:JSON.stringify({lease:'a'.repeat(24)})});
  });
  expect(old.send).not.toHaveBeenCalled();
  expect(onError).not.toHaveBeenCalled();
  expect(view.result.current.active).toBe(true);
  act(()=>sockets[1].onmessage({data:JSON.stringify({error:'마이크를 다시 준비하세요.'})}));
  expect(view.result.current.active).toBe(false);
  expect(onError).toHaveBeenCalledTimes(1);
});

test('HTTP fallback never overlaps a delayed refresh and never retries a recognition request', async () => {
  jest.useFakeTimers();
  const view=renderHook(()=>useLocalSpeech('http://test','iracing',false));
  await act(async()=>view.result.current.activate());
  let finish;
  global.fetch.mockImplementation(url=>url.endsWith('/heartbeat')
    ? new Promise(resolve=>{finish=()=>resolve({ok:true,json:async()=>({})});})
    : Promise.resolve({ok:true,json:async()=>({})}));
  await act(async()=>jest.advanceTimersByTime(60000));
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/heartbeat'))).toHaveLength(1);
  await act(async()=>finish());
  expect(global.fetch.mock.calls.some(([url])=>url.endsWith('/utterances')||url.endsWith('/test'))).toBe(false);
});

test('relative API bases use the current origin and a verified HTTP fallback restores socket keepalive', async () => {
  jest.useFakeTimers();
  const view=renderHook(()=>useLocalSpeech('','iracing',false));
  await act(async()=>view.result.current.activate());
  expect(sockets[0].url.href).toBe('ws://localhost/api/live-coach/local-speech/lease');
  const previous=sockets[0];
  act(()=>previous.onerror());
  await act(async()=>jest.advanceTimersByTime(15000));
  expect(sockets).toHaveLength(2);
  act(()=>sockets[1].onmessage({data:JSON.stringify({lease:'b'.repeat(24)})}));
  act(()=>previous.onclose());
  await act(async()=>jest.advanceTimersByTime(15000));
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/heartbeat'))).toHaveLength(1);
  expect(view.result.current.active).toBe(true);
});

test('an unavailable socket endpoint has bounded reconnects without repeated warnings or activation', async () => {
  jest.useFakeTimers();
  const onError=jest.fn();
  const view=renderHook(()=>useLocalSpeech('http://test','iracing',false,onError));
  await act(async()=>view.result.current.activate());
  for(let attempt=0;attempt<6;attempt+=1){
    act(()=>sockets.at(-1).onerror());
    await act(async()=>jest.advanceTimersByTime(15000));
  }
  expect(sockets).toHaveLength(4);
  expect(global.fetch.mock.calls.filter(([url])=>url.endsWith('/activate'))).toHaveLength(1);
  expect(onError).not.toHaveBeenCalled();
  expect(view.result.current.active).toBe(true);
});
