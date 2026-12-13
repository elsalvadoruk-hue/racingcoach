import React from 'react';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import useSpotter from './useSpotter';
import LiveCoach from './components/LiveCoach';
import useAudioOutput from './useAudioOutput';
import { GameContext } from './lib/gameContext';
import { VOICE_SELECTION_TIMEOUT_MS } from './lib/voiceMutationLane';
import SpotterPanel from './components/SpotterPanel';
import PitWall from './components/PitWall';

jest.mock('./useAudioOutput');
const originalFetch = global.fetch, originalSocket = global.WebSocket, originalXHR = global.XMLHttpRequest;
const reply = (value, status = 200) => ({ status, ok: status >= 200 && status < 300, json: async () => value });
const manifest = (voice, pack) => ({ voice, clips: { test: { audio_base64: `test:${pack || voice}` }, left: { audio_base64: `left:${pack || voice}` } } });
const IR = 'iracing.spotter.settings.iracing', LMU = 'iracing.spotter.settings.lmu';
let serial = 0;
// Each fixture is a separate page/API identity. Production state has no test reset
// and intentionally retains transport uncertainty throughout a page session.
function fixture(saved = {}, game = { selectedGame: 'iracing', activeGame: 'iracing' }) {
  localStorage.clear();
  Object.entries(saved).forEach(([key, value]) => { if (value !== undefined) localStorage.setItem(key, JSON.stringify(value)); });
  const f = { api: `http://identity-${++serial}`, game, requests: [], held: [], server: { packs: {}, voice: 'Fenrir' }, intercept: null, previewHold: null };
  f.audio = { devices: [], outputId: '', supported: false, refresh: jest.fn(), changeOutput: jest.fn(), play: jest.fn(async () => true), stop: jest.fn(),
    volume: 1, muted: false, changeVolume: jest.fn(), toggleMute: jest.fn(), isPlaying: false, cancelPriority: jest.fn(), setPriorityGate: jest.fn() };
  useAudioOutput.mockReturnValue(f.audio);
  global.WebSocket = jest.fn(url => ({ url, close: jest.fn() }));
  global.fetch = jest.fn((url, opts = {}) => {
    if (url.endsWith('/spotter/settings') || url.endsWith('/spotter/prepare')) {
      const body = JSON.parse(opts.body), call = { url, body, signal: opts.signal };
      f.requests.push(call);
      const complete = (status = 200, badManifest = false) => {
        // The server mutates independently of a client's lifecycle or signal.
        if (body.voice_packs == null) {
          if (body.custom_pack) f.server.packs.spotter = body.custom_pack; else delete f.server.packs.spotter;
        } else f.server.packs = { ...body.voice_packs };
        f.server.voice = body.voice;
        f.serverSettings = { ...body };
        return reply(status >= 400 ? { detail: 'synthetic apply failure' } : url.endsWith('/prepare')
          ? badManifest ? { clips: {} } : manifest(body.voice, body.voice_packs?.spotter) : { settings: body }, status);
      };
      if (f.intercept) { const result = f.intercept(call, complete); if (result) return result; }
      return Promise.resolve(complete());
    }
    if (url.includes('/voices/')) {
      const role = url.split('/voices/')[1].split('/')[0];
      const response = reply({ audio_base64: f.server.packs[role] ? `PACK:${role}:${f.server.packs[role]}` : `DEFAULT:${role}` });
      return f.previewHold ? f.previewHold(response) : Promise.resolve(response);
    }
    if (url.endsWith('/status')) return Promise.resolve(reply({ game: f.game.activeGame, connected: false }));
    if (url.endsWith('/custom-voice-packs')) return Promise.resolve(reply({ packs: ['I@1', 'L@1', 'remove@1'].map(key => ({ key, roles: { coach: 1 }, name: key })) }));
    if (url.endsWith('/install-status')) return Promise.resolve(reply({ state: f.externalState || 'IDLE', kind: 'install', id: 'external' }));
    if (url.endsWith('/import')) return f.importing ? f.importing() : Promise.resolve(reply({ imported: { key: 'remove@1' } }));
    if (url.endsWith('/remove')) {
      const { key } = JSON.parse(opts.body); f.server.packs = Object.fromEntries(Object.entries(f.server.packs).filter(([, value]) => value !== key));
      return Promise.resolve(reply({ packs: [] }));
    }
    return Promise.resolve(reply({ notes: [] }));
  });
  f.wrapper = ({ children }) => <GameContext.Provider value={f.game}>{children}</GameContext.Provider>;
  f.mountHook = () => {
    const view = renderHook(() => useSpotter(f.api, f.audio, f.options), { wrapper: f.wrapper });
    f.current = () => view.result.current; f.rerender = view.rerender; return view;
  };
  f.mountHost = () => {
    const Host = () => <f.wrapper><LiveCoach apiBase={f.api} visible>{host => { f.host = host; return null; }}</LiveCoach></f.wrapper>;
    const view = render(<Host />); f.current = () => f.host.spotter; f.rerender = () => view.rerender(<Host />); return view;
  };
  f.setGame = next => { f.game = next; f.rerender(); };
  f.holdNext = () => {
    f.intercept = (call, complete) => { f.intercept = null; return new Promise(resolve => f.held.push({ call, finish: (status = 200) => resolve(complete(status)) })); };
  };
  return f;
}
const ready = f => waitFor(() => expect(f.current().voiceSelectionReady).toBe(true));
afterEach(() => { global.fetch = originalFetch; global.WebSocket = originalSocket; global.XMLHttpRequest = originalXHR; jest.useRealTimers(); jest.restoreAllMocks(); });

test.each([undefined, { voice: 'Fenrir', voice_packs: {} }, { voice: 'Fenrir', voice_packs: { coach: 'L@1' } }])('D1 remount applies exact default/custom target %j before preview', async lmu => {
  const f = fixture({ [IR]: { voice_packs: { coach: 'I@1' } }, [LMU]: lmu });
  const first = f.mountHost(); await ready(f); first.unmount();
  f.game = { selectedGame: 'lmu', activeGame: 'lmu' };
  const next = f.mountHost(); await ready(f);
  expect(f.server.packs).toEqual(lmu?.voice_packs || {});
  expect(f.requests.at(-1).body.voice_packs).toEqual(lmu?.voice_packs || {});
  await act(async () => f.host.testVoice('coach'));
  expect(f.audio.play).toHaveBeenLastCalledWith(lmu?.voice_packs?.coach ? 'PACK:coach:L@1' : 'DEFAULT:coach', expect.anything(), expect.anything());
  expect(localStorage.getItem(LMU)).toBe(lmu === undefined ? null : JSON.stringify(lmu));
  next.unmount();
});

test.each([undefined, { voice: 'Fenrir' }, { voice: 'Fenrir', voice_packs: {} }, { custom_pack: 'legacy@1' }])('D2 same-hook transition sends explicit map for %j', async ir => {
  const f = fixture({ [IR]: ir, [LMU]: { voice_packs: { coach: 'L@1' } } }, { selectedGame: 'iracing', activeGame: 'lmu' });
  const hook = f.mountHook();
  await waitFor(() => expect(f.server.packs).toEqual({ coach: 'L@1' }));
  await act(async () => f.setGame({ selectedGame: 'iracing', activeGame: 'iracing' })); await ready(f);
  const expected = ir?.custom_pack ? { spotter: ir.custom_pack } : {};
  expect(f.requests.at(-1).body.voice_packs).toEqual(expected); expect(f.server.packs).toEqual(expected);
  expect(localStorage.getItem(IR)).toBe(ir === undefined ? null : JSON.stringify(ir)); hook.unmount();
});

test('F2 mount request holds raw ownership through active-game transition without lost target', async () => {
  const f = fixture({ [IR]: { voice_packs: { coach: 'I@1' } }, [LMU]: { voice_packs: { coach: 'L@1' } } });
  f.holdNext(); const hook = f.mountHook(); await waitFor(() => expect(f.held).toHaveLength(1));
  await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
  expect(f.current().voiceSelectionReady).toBe(false); expect(f.requests).toHaveLength(1);
  expect(f.held[0].call.signal).toBeUndefined();
  await act(async () => f.held[0].finish()); await ready(f);
  expect(f.requests.map(x => x.body.voice_packs)).toEqual([{ coach: 'I@1' }, { coach: 'L@1' }]);
  expect(f.server.packs).toEqual({ coach: 'L@1' }); hook.unmount();
});

test.each([422, 500])('D3/X4 terminal HTTP %s after mutation blocks preview until one deliberate retry', async status => {
  const f = fixture({ [IR]: { voice_packs: { coach: 'I@1' } } });
  f.intercept = (_call, complete) => Promise.resolve(complete(status));
  const view = f.mountHost(); await waitFor(() => expect(f.current().selectionSync.status).toBe('error'));
  await act(async () => f.host.testVoice('coach')); expect(f.audio.play).not.toHaveBeenCalled();
  expect(f.requests).toHaveLength(1); expect(f.server.packs).toEqual({ coach: 'I@1' });
  f.intercept = null; await act(async () => f.current().retrySelection()); await ready(f);
  expect(f.requests).toHaveLength(2);
  await act(async () => f.host.testVoice('coach')); expect(f.audio.play).toHaveBeenCalledWith('PACK:coach:I@1', expect.anything(), expect.anything());
  expect(fetch.mock.calls.filter(([url]) => url.endsWith('/radio-audio'))).toHaveLength(0); view.unmount();
});

test('X1/X2 transport uncertainty sticks across success while start/settings/disable remain usable', async () => {
  const f = fixture();
  let lateServerMutation;
  f.intercept = (_call, complete) => { lateServerMutation = complete; f.intercept = null; return Promise.reject(new TypeError('lost response')); };
  const hook = f.mountHook(); await waitFor(() => expect(f.current().selectionSync.status).toBe('unknown'));
  expect(f.current().selectionSync.canRetry).toBe(false); expect(f.current().settingsBusy).toBe(false);
  await act(async () => f.current().changeSettings({ voice: 'Algieba' }));
  await act(async () => f.current().toggle()); expect(f.current().enabled).toBe(true);
  expect(f.server.voice).toBe('Algieba');
  lateServerMutation(); expect(f.server.voice).toBe('Fenrir');
  await act(async () => f.current().test());
  expect(f.audio.play).toHaveBeenCalledWith('test:Algieba', expect.anything(), expect.anything());
  await act(async () => f.current().changeSettings({ traffic_enabled: false }));
  expect(f.requests.at(-1).body.traffic_enabled).toBe(false);
  expect(f.current().voiceSelectionReady).toBe(false); expect(f.current().selectionSync.status).toBe('unknown');
  act(() => { f.current().toggle(); }); expect(f.current().enabled).toBe(false); hook.unmount();
});

test('automatic alerts and latest nonvoice edits retain an in-flight explicit voice choice', async () => {
  const f = fixture(); f.options = { wallAlerts: { battle: true } };
  const hook = f.mountHook(); await ready(f); await act(async () => f.current().toggle());
  f.holdNext(); let edit, settings;
  act(() => { edit = f.current().changeSettings({ voice: 'Algieba', voice_packs: { coach: 'I@1' } }); });
  await waitFor(() => expect(f.held).toHaveLength(1));
  f.options = { wallAlerts: { battle: false } }; f.rerender();
  act(() => { settings = f.current().changeSettings({ traffic_enabled: false }); });
  expect(f.current().settings.voice).toBe('Fenrir');
  await act(async () => { f.held[0].finish(); await edit; await settings; }); await ready(f);
  expect(f.server).toEqual({ voice: 'Algieba', packs: { coach: 'I@1' } });
  expect(f.requests.at(-1).body).toMatchObject({ voice: 'Algieba', traffic_enabled: false, wall_alerts: { battle: false } });
  expect(JSON.parse(localStorage.getItem(IR))).toMatchObject({ voice: 'Algieba', traffic_enabled: false, voice_packs: { coach: 'I@1' } });
  await act(async () => f.current().test()); expect(f.audio.play).toHaveBeenCalledWith('test:Algieba', expect.anything(), expect.anything());
  hook.unmount();
});

test.each(['422', 'bad manifest'])('X4 prepare %s after server mutation is terminal, with manual retry and no retry loop', async failure => {
  const f = fixture(); const hook = f.mountHook(); await ready(f);
  f.intercept = (_call, complete) => Promise.resolve(complete(failure === '422' ? 422 : 200, failure === 'bad manifest'));
  await act(async () => f.current().toggle());
  expect(f.current().selectionSync).toMatchObject({ status: 'error', canRetry: true });
  expect(f.current().enabled).toBe(false); expect(f.current().voiceSelectionReady).toBe(false);
  const count = f.requests.length; f.rerender(); await act(async () => { await Promise.resolve(); }); expect(f.requests).toHaveLength(count);
  f.intercept = null; await act(async () => f.current().retrySelection()); await ready(f);
  expect(f.requests).toHaveLength(count + 1); expect(f.server.packs).toEqual({}); hook.unmount();
});

test('X6 external RUNNING with InstallBusy is a terminal error until one manual retry', async () => {
  const f = fixture(); f.externalState = 'RUNNING';
  f.intercept = () => Promise.resolve(reply({ detail: 'InstallBusy' }, 422));
  const hook = f.mountHook(); await waitFor(() => expect(f.current().selectionSync.status).toBe('error'));
  expect(f.current().selectionSync.canRetry).toBe(true);
  const count = f.requests.length; f.rerender(); await act(async () => { await Promise.resolve(); }); expect(f.requests).toHaveLength(count);
  f.externalState = 'IDLE'; f.intercept = null;
  await act(async () => f.current().retrySelection()); await ready(f);
  expect(f.requests).toHaveLength(count + 1); hook.unmount();
});

test.each(['array', 'null', 'invalid JSON'])('malformed successful settings response (%s) is terminal and permits one manual retry', async kind => {
  const f = fixture();
  f.intercept = (_call, complete) => {
    complete();
    return Promise.resolve({ ok: true, status: 200, json: async () => {
      if (kind === 'invalid JSON') throw new SyntaxError('bad JSON');
      return kind === 'array' ? [] : null;
    } });
  };
  const hook = f.mountHook(); await waitFor(() => expect(f.current().selectionSync.status).toBe('error'));
  expect(f.current().selectionSync.canRetry).toBe(true); expect(f.requests).toHaveLength(1);
  f.intercept = null; await act(async () => f.current().retrySelection()); await ready(f);
  expect(f.requests).toHaveLength(2); hook.unmount();
});

test('X5 all start/cache/settings/alerts/edit paths send explicit maps without confirmation scans', async () => {
  const f = fixture(); f.options = { wallAlerts: { battle: true } };
  const hook = f.mountHook(); await ready(f);
  const lists = fetch.mock.calls.filter(([url]) => url.endsWith('/custom-voice-packs')).length;
  await act(async () => f.current().toggle()); await act(async () => f.current().toggle()); await act(async () => f.current().toggle());
  await act(async () => f.current().changeSettings({ repeat_seconds: 5 }));
  f.options = { wallAlerts: { battle: false } }; f.rerender(); await ready(f);
  await act(async () => f.current().changeSettings({ voice_packs: { coach: 'I@1' } })); await ready(f);
  expect(f.requests.length).toBeGreaterThanOrEqual(6);
  for (const { body, signal } of f.requests) { expect(body).toHaveProperty('voice_packs'); expect(body.custom_pack).toBe(body.voice_packs.spotter || null); expect(signal).toBeUndefined(); }
  expect(fetch.mock.calls.filter(([url]) => url.endsWith('/radio-audio'))).toHaveLength(0);
  expect(fetch.mock.calls.filter(([url]) => url.endsWith('/custom-voice-packs'))).toHaveLength(lists); hook.unmount();
});

test.each(['delayed', 'unknown', 'error'])('recovery UI presents %s honestly without an endless progress indicator', async state => {
  jest.useFakeTimers(); const f = fixture();
  if (state === 'delayed') f.holdNext();
  if (state === 'unknown') f.intercept = () => Promise.reject(new TypeError('lost response'));
  if (state === 'error') f.intercept = () => Promise.resolve(reply({ detail: 'terminal failure' }, 500));
  const hook = f.mountHook(); await act(async () => { await Promise.resolve(); });
  if (state === 'delayed') await act(async () => { jest.advanceTimersByTime(VOICE_SELECTION_TIMEOUT_MS); });
  expect(f.current().selectionSync.status).toBe(state);
  const view = render(<><SpotterPanel apiBase={f.api} spotter={f.current()} /><PitWall spotter={f.current()} preferences={{ alerts: {}, level: 'all' }} /></>);
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
  expect(screen.queryByText('목소리를 적용하지 못했습니다') === null).toBe(state === 'delayed');
  expect(screen.queryAllByRole('button', { name: '목소리 다시 적용' })).toHaveLength(state === 'error' ? 2 : 0);
  expect(screen.getByRole('button', { name: '스포터 켜기' })).toBeEnabled();
  expect(screen.getAllByRole('button', { name: '목소리 들어보기' }).every(button => button.disabled)).toBe(true);
  expect(screen.queryAllByText(/화면 새로고침만으로는 확인되지 않습니다/).length > 0).toBe(state === 'unknown');
  if (state === 'delayed') await act(async () => f.held[0].finish());
  expect(f.current().voiceSelectionReady).toBe(state === 'delayed');
  view.unmount(); hook.unmount();
});

test('X3 start and latest settings survive a raw request beyond 60 seconds without an abort', async () => {
  jest.useFakeTimers(); const f = fixture(); f.holdNext(); const hook = f.mountHook();
  await act(async () => { await Promise.resolve(); }); expect(f.held).toHaveLength(1);
  let start, settings;
  act(() => { start = f.current().toggle(); });
  act(() => { settings = f.current().changeSettings({ traffic_enabled: false }); });
  await act(async () => { jest.advanceTimersByTime(VOICE_SELECTION_TIMEOUT_MS); });
  expect(f.current().selectionSync.status).toBe('delayed'); expect(f.current().settingsBusy).toBe(false);
  expect(f.requests).toHaveLength(1); expect(f.held[0].call.signal).toBeUndefined();
  await act(async () => { f.held[0].finish(); await start; await settings; });
  expect(f.current().enabled).toBe(true); expect(f.current().voiceSelectionReady).toBe(true);
  expect(f.requests.at(-1).body.traffic_enabled).toBe(false); hook.unmount();
});

test('X8 old raw prepare completes before a new game, even across unmount and remount', async () => {
  const f = fixture({ [LMU]: { voice: 'Aoede', voice_packs: { coach: 'L@1' } } });
  const first = f.mountHook(); await ready(f); await act(async () => f.current().toggle());
  f.holdNext(); let edit;
  act(() => { edit = f.current().changeSettings({ voice: 'Algieba' }); });
  await waitFor(() => expect(f.held).toHaveLength(1)); first.unmount();
  f.game = { selectedGame: 'lmu', activeGame: 'lmu' }; const second = f.mountHook();
  await act(async () => { await Promise.resolve(); }); const before = f.requests.length;
  expect(f.current().voiceSelectionReady).toBe(false);
  await act(async () => { f.held[0].finish(); await edit; }); await ready(f);
  expect(f.requests).toHaveLength(before + 1); expect(f.server.voice).toBe('Aoede'); expect(f.server.packs).toEqual({ coach: 'L@1' });
  expect(localStorage.getItem(IR)).toBeNull(); second.unmount();
});

test('latest A-B-A target and stop do not resurrect a stale start', async () => {
  const f = fixture({ [LMU]: { voice: 'Aoede' } }); f.holdNext(); const hook = f.mountHook();
  await waitFor(() => expect(f.held).toHaveLength(1));
  await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
  await act(async () => f.setGame({ selectedGame: 'iracing', activeGame: 'iracing' }));
  let start; act(() => { start = f.current().toggle(); }); act(() => { f.current().toggle(); });
  expect(f.current().enabled).toBe(false); expect(f.current().preparing).toBe(false);
  await act(async () => { f.held[0].finish(); await start; });
  expect(f.current().enabled).toBe(false); expect(f.requests).toHaveLength(1); hook.unmount();
});

test('owned install queues latest game, while conflicting remove sends no request', async () => {
  const f = fixture({ [LMU]: { voice_packs: { coach: 'L@1' } } }); const hook = f.mountHook(); await ready(f);
  let finish, install;
  f.importing = () => new Promise(resolve => { finish = () => resolve(reply({ imported: { key: 'installed@1' } })); });
  act(() => { install = f.current().library.install('synthetic'); });
  await act(async () => { await expect(f.current().library.remove('installed@1', false)).rejects.toThrow('진행 중'); });
  expect(fetch.mock.calls.filter(([url]) => url.endsWith('/remove'))).toHaveLength(0);
  await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
  expect(f.requests).toHaveLength(1);
  await act(async () => { finish(); await install; }); await ready(f);
  expect(f.server.packs).toEqual({ coach: 'L@1' }); hook.unmount();
});

test('X7 removal canonicalizes memory without extra persistence or resurrection on reinstall', async () => {
  const f = fixture({ [IR]: { voice_packs: { coach: 'remove@1', strategy: 'keep@1' }, traffic_enabled: false }, [LMU]: { voice_packs: { coach: 'remove@1' }, pit_box_enabled: false } });
  const hook = f.mountHook(); await ready(f);
  const writes = jest.spyOn(Storage.prototype, 'setItem');
  await act(async () => f.current().library.remove('remove@1', false)); await ready(f);
  expect(writes).toHaveBeenCalledTimes(2);
  expect(f.server.packs).toEqual({ strategy: 'keep@1' }); expect(f.current().settings.traffic_enabled).toBe(false);
  await act(async () => f.current().library.install('synthetic'));
  expect(f.current().settings.voice_packs).toEqual({ strategy: 'keep@1' });
  expect(writes).toHaveBeenCalledTimes(2); writes.mockRestore(); hook.unmount();
});

test('stable primitive identity accepts a pending preview but a later synchronization invalidates queued playback', async () => {
  const f = fixture({ [IR]: { voice_packs: { coach: 'I@1' } } }); const view = f.mountHost(); await ready(f);
  let finish, preview;
  f.previewHold = response => new Promise(resolve => { finish = () => resolve(response); });
  act(() => { preview = f.host.testVoice('coach'); }); await waitFor(() => expect(finish).toBeDefined());
  f.rerender(); await act(async () => { finish(); await preview; });
  expect(f.audio.play).toHaveBeenCalledTimes(1);
  const valid = f.audio.play.mock.calls[0][2].valid; expect(valid()).toBe(true);
  await act(async () => f.current().changeSettings({ voice_packs: {} }));
  expect(valid()).toBe(false); view.unmount();
});

const safetyLeft = async f => {
  const socket = global.WebSocket.mock.results.at(-1).value;
  await act(async () => socket.onmessage({ data: JSON.stringify({ type: 'spotter', active: true, occupied: true,
    state: 2, raw_state: 2, run_id: 'v2-safety', serial: 1,
    events: [{ serial: 1, key: 'left', state: 2, run_id: 'v2-safety', expires_in_ms: 500 }] }) }));
  expect(f.audio.play).toHaveBeenCalledWith(`left:${f.current().settings.voice}`, 'audio/mpeg', expect.any(Object));
};

// The request completes on the mocked server even when its UI owner is stale.
const holdMediaPhase = (f, phase) => {
  f.intercept = (call, complete) => {
    if (!call.url.endsWith(`/${phase}`)) return undefined;
    f.intercept = null;
    return new Promise((resolve, reject) => f.held.push({ call,
      finish: (status = 200, malformed = false) => resolve(complete(status, malformed)),
      reject: () => reject(new TypeError('lost media response')) }));
  };
};
const mediaSupersede = (f, trigger) => act(() => {
  if (trigger === 'settings') f.current().changeSettings({ repeat_seconds: 5 });
  else {
    f.options = { ...f.options, ...(trigger === 'alert' ? { wallAlerts: { fuel: false } } : { specialists: false }) };
    f.rerender();
  }
});
const deliverCurrentLeft = async (f, tag) => {
  const socket = WebSocket.mock.results.at(-1).value;
  expect(socket.close).not.toHaveBeenCalled();
  expect(socket.url).toContain(f.api.replace(/^http/, 'ws'));
  f.audio.play.mockClear();
  await act(async () => socket.onmessage({ data: JSON.stringify({ type: 'spotter', active: true, occupied: true,
    state: 2, raw_state: 2, run_id: `media-${serial}`, serial: 11,
    events: [{ serial: 11, key: 'left', state: 2, run_id: `media-${serial}`, expires_in_ms: 500 }] }) }));
  expect(f.audio.play).toHaveBeenCalledWith(`left:${tag}`, 'audio/mpeg', expect.any(Object));
  expect(f.current().error).toBe('');
};

describe('V3 enabled media readiness sequences', () => {
  const matrix = ['missing', 'mismatched', 'valid'].flatMap(media => ['settings', 'prepare']
    .flatMap(phase => ['settings', 'alert', 'specialists'].map(trigger => [media, phase, trigger])));
  test.each(matrix)('%s clips, held %s, superseded by %s: ready delivers the current left clip', async (media, phase, trigger) => {
    const pack = `matrix-${serial + 1}@1`;
    const f = fixture({ [IR]: { voice_packs: media === 'mismatched' ? { spotter: pack } : {} }, [LMU]: { voice: 'Aoede' } });
    f.options = { specialists: true, wallAlerts: { fuel: true } };
    const view = f.mountHook(); await ready(f); await act(async () => f.current().toggle());
    const socketsBefore = WebSocket.mock.calls.length;
    holdMediaPhase(f, phase);
    if (media === 'missing') await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    else if (media === 'mismatched') await act(async () => f.current().library.remove(pack, false));
    else act(() => { f.current().retrySelection(); });
    await waitFor(() => expect(f.held).toHaveLength(1));
    const before = f.requests.length;
    mediaSupersede(f, trigger);
    expect(f.current().voiceSelectionReady).toBe(false);
    expect(f.requests).toHaveLength(before);
    await act(async () => f.held[0].finish()); await ready(f);
    const tail = f.requests.slice(before);
    expect(tail.map(r => r.url.split('/').at(-1))).toEqual(media === 'valid' ? ['settings'] : ['settings', 'prepare']);
    expect(f.server).toEqual({ voice: media === 'missing' ? 'Aoede' : 'Fenrir', packs: {} });
    expect(WebSocket).toHaveBeenCalledTimes(socketsBefore + (media === 'missing' ? 1 : 0));
    expect(f.current().enabled).toBe(true);
    await deliverCurrentLeft(f, media === 'missing' ? 'Aoede' : 'Fenrir');
    const count = f.requests.length; f.rerender(); await act(async () => { await Promise.resolve(); });
    expect(f.requests).toHaveLength(count);
    expect(fetch.mock.calls.filter(([url]) => url.endsWith('/radio-audio'))).toHaveLength(0); view.unmount();
  });

  test.each(['missing', 'mismatched', 'valid'])('successful removal completion with %s media preserves the latest target requirement', async media => {
    const pack = `completion-${serial + 1}@1`;
    const f = fixture({ [IR]: { voice_packs: media === 'mismatched' ? { spotter: pack } : {} }, [LMU]: { voice: 'Aoede' } });
    const view = f.mountHook(); await ready(f); await act(async () => f.current().toggle());
    const before = f.requests.length, fetchBefore = fetch;
    let finish, removal;
    global.fetch = jest.fn((url, opts) => url.endsWith('/remove') ? new Promise(resolve => {
      finish = async () => resolve(await fetchBefore(url, opts));
    }) : fetchBefore(url, opts));
    act(() => { removal = f.current().library.remove(media === 'mismatched' ? pack : `unused-${serial}@1`, false); });
    if (media === 'missing') await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    expect(f.requests).toHaveLength(before);
    await act(async () => { await finish(); await removal; }); await ready(f);
    expect(f.requests.slice(before).map(r => r.url.split('/').at(-1))).toEqual(media === 'valid' ? ['settings'] : ['settings', 'prepare']);
    expect(f.server.packs).toEqual({}); expect(f.current().enabled).toBe(true);
    await deliverCurrentLeft(f, media === 'missing' ? 'Aoede' : 'Fenrir'); view.unmount();
  });

  test.each(['missing', 'mismatched'].flatMap(media => [422, 500, 'malformed', 'transport'].map(failure => [media, failure])))
  ('latest prepare fails (%s media, %s): off, no stale left audio, explicit start recovers', async (media, failure) => {
    const pack = `failure-${serial + 1}@1`;
    const f = fixture({ [IR]: { voice_packs: media === 'mismatched' ? { spotter: pack } : {} }, [LMU]: { voice: 'Aoede' } });
    f.options = { wallAlerts: { fuel: true } };
    const view = f.mountHook(); await ready(f); await act(async () => f.current().toggle());
    holdMediaPhase(f, 'settings');
    if (media === 'missing') await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    else await act(async () => f.current().library.remove(pack, false));
    await waitFor(() => expect(f.held).toHaveLength(1));
    mediaSupersede(f, 'alert');
    f.intercept = (call, complete) => {
      if (!call.url.endsWith('/prepare')) return undefined;
      f.intercept = null;
      return failure === 'transport' ? Promise.reject(new TypeError('lost prepare'))
        : Promise.resolve(complete(failure === 'malformed' ? 200 : failure, failure === 'malformed'));
    };
    await act(async () => f.held[0].finish());
    await waitFor(() => expect(f.current().settingsBusy).toBe(false));
    expect(f.current()).toMatchObject({ enabled: false, voiceSelectionReady: false });
    expect(f.current().error).toContain('다시 켜서');
    expect(WebSocket.mock.results.every(({ value }) => value.close.mock.calls.length > 0)).toBe(true);
    f.audio.play.mockClear();
    const old = WebSocket.mock.results.at(-1).value;
    await act(async () => old.onmessage({ data: JSON.stringify({ type: 'spotter', active: true, occupied: true,
      state: 2, raw_state: 2, run_id: 'closed', serial: 1, events: [{ serial: 1, key: 'left', state: 2, run_id: 'closed', expires_in_ms: 500 }] }) }));
    expect(f.audio.play).not.toHaveBeenCalled();
    const count = f.requests.length; f.rerender(); await act(async () => { await Promise.resolve(); }); expect(f.requests).toHaveLength(count);
    await act(async () => f.current().toggle()); expect(f.current().enabled).toBe(true);
    expect(f.current().voiceSelectionReady).toBe(failure !== 'transport');
    expect(f.server.packs).toEqual({}); await deliverCurrentLeft(f, media === 'missing' ? 'Aoede' : 'Fenrir'); view.unmount();
  });

  test.each(['settings', 'prepare'].flatMap(phase => ['before', 'after'].map(when => [phase, when])))
  ('stop %s response phase %s raw completion cannot resurrect a coalesced start', async (phase, when) => {
    const f = fixture({ [LMU]: { voice: 'Aoede' } }); const view = f.mountHook(); await ready(f);
    await act(async () => f.current().toggle()); holdMediaPhase(f, phase);
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    await waitFor(() => expect(f.held).toHaveLength(1)); mediaSupersede(f, 'settings');
    if (when === 'before') act(() => { f.current().toggle(); });
    await act(async () => f.held[0].finish());
    if (when === 'after') { await ready(f); act(() => { f.current().toggle(); }); }
    expect(f.current()).toMatchObject({ enabled: false, preparing: false, startPending: false });
    expect(WebSocket.mock.results.every(({ value }) => value.close.mock.calls.length > 0)).toBe(true);
    const count = f.requests.length; f.rerender(); await act(async () => { await Promise.resolve(); }); expect(f.requests).toHaveLength(count);
    expect(f.held[0].call.signal).toBeUndefined(); view.unmount();
  });

  test.each(['iracing', 'lmu'])('held A-B-A sequence followed by settings ends with matching %s media', async game => {
    const f = fixture({ [LMU]: { voice: 'Aoede' } }); const view = f.mountHook(); await ready(f);
    await act(async () => f.current().toggle()); holdMediaPhase(f, 'prepare');
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    await waitFor(() => expect(f.held).toHaveLength(1));
    await act(async () => f.setGame({ selectedGame: 'iracing', activeGame: 'iracing' }));
    await act(async () => f.setGame({ selectedGame: game, activeGame: game }));
    mediaSupersede(f, 'settings'); await act(async () => f.held[0].finish()); await ready(f);
    expect(f.server).toEqual({ voice: game === 'lmu' ? 'Aoede' : 'Fenrir', packs: {} });
    await deliverCurrentLeft(f, game === 'lmu' ? 'Aoede' : 'Fenrir'); view.unmount();
  });

  test.each([200, 500])('old API prepare response %s cannot replace ready current API media', async status => {
    const f = fixture({ [LMU]: { voice: 'Aoede' } }); f.options = { wallAlerts: { fuel: true } };
    const view = f.mountHook(); await ready(f); await act(async () => f.current().toggle());
    const maps = new Map(), fetchBefore = fetch, oldApi = f.api;
    global.fetch = jest.fn(async (url, opts) => {
      const response = await fetchBefore(url, opts);
      if (url.endsWith('/settings') || url.endsWith('/prepare')) maps.set(url.split('/api/')[0], JSON.parse(opts.body));
      return response;
    });
    holdMediaPhase(f, 'prepare'); let edit;
    act(() => { edit = f.current().changeSettings({ voice: 'Algieba' }); });
    await waitFor(() => expect(f.held).toHaveLength(1));
    f.api = `${oldApi}-new`; holdMediaPhase(f, 'settings');
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    await waitFor(() => expect(f.held).toHaveLength(2)); mediaSupersede(f, 'alert');
    await act(async () => f.held[1].finish()); await ready(f);
    await act(async () => { f.held[0].finish(status); await edit; });
    expect(maps.get(f.api)).toMatchObject({ voice: 'Aoede', voice_packs: {} });
    expect(maps.get(oldApi)).toMatchObject({ voice: 'Algieba' });
    expect(f.current().voiceSelectionReady).toBe(true); await deliverCurrentLeft(f, 'Aoede'); view.unmount();
  });
});

describe('V2 reviewed integration regressions', () => {
  test.each([false, true].flatMap(warm => [422, 500, 'malformed'].map(failure => [warm, failure])))
  ('queued voice edit start (warm=%s, failure=%s) never starts from rollback', async (warm, failure) => {
    const f = fixture(); const hook = f.mountHook(); await ready(f);
    if (warm) { await act(async () => f.current().toggle()); act(() => { f.current().toggle(); }); }
    const sockets = WebSocket.mock.calls.length;
    f.holdNext(); let edit, start;
    act(() => { edit = f.current().changeSettings({ voice: 'Algieba' }); });
    await waitFor(() => expect(f.held).toHaveLength(1));
    act(() => { start = f.current().toggle(); });
    f.intercept = (_call, complete) => {
      f.intercept = null;
      return Promise.resolve(complete(failure === 'malformed' ? 200 : failure, failure === 'malformed'));
    };
    await act(async () => { f.held[0].finish(); await edit; await start; });
    expect(f.current()).toMatchObject({ enabled: false, preparing: false, voiceSelectionReady: false });
    expect(WebSocket).toHaveBeenCalledTimes(sockets);
    expect(f.server.voice).toBe('Fenrir');
    expect(f.requests.at(-1)).toMatchObject({ body: { voice: 'Fenrir', voice_packs: {} } });
    expect(f.requests.at(-1).url).toMatch(/settings$/);
    // Pending intent was cleared: the next click starts rather than cancels.
    await act(async () => f.current().toggle());
    expect(f.current().enabled).toBe(true); expect(WebSocket).toHaveBeenCalledTimes(sockets + 1);
    await safetyLeft(f); hook.unmount();
  });

  test.each([false, true].flatMap(warm => [422, 500, 'malformed'].map(failure => [warm, failure])))
  ('queued start (warm=%s, failure=%s) preserves its earlier acknowledged nonvoice edit', async (warm, failure) => {
    const f = fixture(); const hook = f.mountHook(); await ready(f);
    if (warm) { await act(async () => f.current().toggle()); act(() => { f.current().toggle(); }); }
    const sockets = WebSocket.mock.calls.length;
    f.holdNext(); let edit, start;
    act(() => { edit = f.current().changeSettings({ repeat_seconds: 5 }); });
    await waitFor(() => expect(f.held).toHaveLength(1));
    act(() => { start = f.current().toggle(); });
    const before = f.requests.length;
    f.intercept = (_call, complete) => {
      f.intercept = null;
      return Promise.resolve(complete(failure === 'malformed' ? 200 : failure, failure === 'malformed'));
    };
    // A warm exact cached start uses PUT; malformed JSON tests that path too.
    if (warm && failure === 'malformed') f.intercept = (_call, complete) => {
      f.intercept = null; complete(); return Promise.resolve(reply(null));
    };
    await act(async () => { f.held[0].finish(); await edit; await start; });
    expect(f.current()).toMatchObject({ enabled: false, preparing: false, settings: { repeat_seconds: 5 } });
    expect(f.serverSettings.repeat_seconds).toBe(5);
    expect(JSON.parse(localStorage.getItem(IR)).repeat_seconds).toBe(5);
    expect(f.requests).toHaveLength(before + 1); expect(WebSocket).toHaveBeenCalledTimes(sockets);
    expect(f.server.packs).toEqual({});
    await act(async () => f.current().toggle()); expect(f.current().enabled).toBe(true);
    await safetyLeft(f); hook.unmount();
  });

  test('active voice edit rollback retains the prepared old safety voice', async () => {
    const f = fixture(); const hook = f.mountHook(); await ready(f);
    await act(async () => f.current().toggle()); const socket = WebSocket.mock.results[0].value;
    f.intercept = (_call, complete) => { f.intercept = null; return Promise.resolve(complete(500)); };
    await act(async () => f.current().changeSettings({ voice: 'Algieba' }));
    expect(f.current().enabled).toBe(true); expect(f.server.voice).toBe('Fenrir');
    expect(socket.close).not.toHaveBeenCalled(); expect(WebSocket).toHaveBeenCalledTimes(1);
    await safetyLeft(f); hook.unmount();
  });

  test.each([false, true])('nonvoice failure keeps local settings and left safety (sticky=%s)', async sticky => {
    const f = fixture();
    if (sticky) f.intercept = () => { f.intercept = null; return Promise.reject(new TypeError('lost mount')); };
    const hook = f.mountHook();
    await waitFor(() => expect(f.current().selectionSync.status).toBe(sticky ? 'unknown' : 'ready'));
    await act(async () => f.current().toggle()); const socket = WebSocket.mock.results[0].value;
    const before = f.requests.length;
    f.intercept = (_call, complete) => Promise.resolve(complete(500));
    await act(async () => f.current().changeSettings({ repeat_seconds: 5, traffic_enabled: false }));
    expect(f.current()).toMatchObject({ enabled: true, voiceSelectionReady: false, settings: { repeat_seconds: 3, traffic_enabled: true } });
    expect(f.requests).toHaveLength(before + 1); expect(socket.close).not.toHaveBeenCalled();
    expect(WebSocket).toHaveBeenCalledTimes(1); expect(f.server.voice).toBe('Fenrir');
    await safetyLeft(f); hook.unmount();
  });

  test.each([500, 'transport'])('failed game switch %s leaves off and explicit start recovers safety', async failure => {
    const f = fixture({ [LMU]: { voice: 'Aoede' } }); const hook = f.mountHook(); await ready(f);
    await act(async () => f.current().toggle()); const old = WebSocket.mock.results[0].value;
    f.intercept = (_call, complete) => { f.intercept = null; return failure === 'transport'
      ? Promise.reject(new TypeError('lost switch')) : Promise.resolve(complete(500)); };
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    await waitFor(() => expect(f.current().settingsBusy).toBe(false));
    expect(f.current().enabled).toBe(false); expect(old.close).toHaveBeenCalledTimes(1);
    expect(f.current().error).toContain('다시 켜서'); expect(WebSocket).toHaveBeenCalledTimes(1);
    await act(async () => f.current().toggle()); expect(f.current().enabled).toBe(true);
    expect(WebSocket).toHaveBeenCalledTimes(2); expect(f.server.voice).toBe('Aoede');
    expect(f.current().voiceSelectionReady).toBe(failure !== 'transport');
    await safetyLeft(f); hook.unmount();
  });

  test.each([false, true])('both cached games are cleaned before reinstall (storage unavailable=%s)', async unavailable => {
    const f = fixture(); const hook = f.mountHook(); await ready(f);
    const reads = unavailable ? jest.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw Error('unavailable'); }) : null;
    const writes = jest.spyOn(Storage.prototype, 'setItem');
    if (unavailable) writes.mockImplementation(() => { throw Error('unavailable'); });
    const packs = { spotter: 'remove@1', coach: 'remove@1', race: 'remove@1', strategy: 'keep@1' };
    await act(async () => f.current().changeSettings({ voice_packs: packs, traffic_enabled: false }));
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'iracing' }));
    await act(async () => f.current().changeSettings({ voice_packs: packs, pit_box_enabled: false, repeat_seconds: 5 }));
    await act(async () => f.setGame({ selectedGame: 'iracing', activeGame: 'iracing' }));
    writes.mockClear();
    await act(async () => f.current().library.remove('remove@1', false)); await ready(f);
    expect(writes).toHaveBeenCalledTimes(unavailable ? 0 : 2);
    await act(async () => f.current().library.install('synthetic'));
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' })); await ready(f);
    expect(f.server.packs).toEqual({ strategy: 'keep@1' });
    expect(f.current().settings).toMatchObject({ voice_packs: { strategy: 'keep@1' }, pit_box_enabled: false, repeat_seconds: 5 });
    expect(writes).toHaveBeenCalledTimes(unavailable ? 0 : 2);
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'iracing' }));
    await act(async () => f.current().changeSettings({ repeat_seconds: 2 }));
    expect(f.current().settings.voice_packs).toEqual({ strategy: 'keep@1' });
    const persisted = unavailable ? null : JSON.parse(localStorage.getItem(LMU)).voice_packs;
    expect(persisted).toEqual(unavailable ? null : { strategy: 'keep@1' });
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' })); await ready(f);
    // Reinstall permits a new intentional choice, not resurrection of a cache.
    await act(async () => f.current().changeSettings({ voice_packs: { coach: 'remove@1', strategy: 'keep@1' } })); await ready(f);
    expect(f.server.packs).toEqual({ coach: 'remove@1', strategy: 'keep@1' });
    await act(async () => f.setGame({ selectedGame: 'iracing', activeGame: 'iracing' })); await ready(f);
    expect(f.server.packs).toEqual({ strategy: 'keep@1' }); expect(f.current().settings.traffic_enabled).toBe(false);
    reads?.mockRestore(); writes.mockRestore(); hook.unmount();
  });

  test.each(['success', 'http', 'transport'])('unrelated removal reconciles once without a loop: %s', async outcome => {
    const f = fixture({ [IR]: { voice_packs: { coach: 'I@1' } }, [LMU]: { voice_packs: { coach: 'unrelated@1' } } });
    const hook = f.mountHook(); await ready(f); const before = f.requests.length;
    if (outcome !== 'success') f.intercept = (_call, complete) => outcome === 'http'
      ? Promise.resolve(complete(500)) : Promise.reject(new TypeError('lost reconcile'));
    await act(async () => f.current().library.remove('unrelated@1', false));
    await waitFor(() => expect(f.current().settingsBusy).toBe(false));
    expect(f.requests).toHaveLength(before + 1); expect(f.requests.at(-1).url).toMatch(/settings$/);
    expect(f.current().voiceSelectionReady).toBe(outcome === 'success');
    expect(f.server.packs).toEqual({ coach: 'I@1' });
    f.rerender(); await act(async () => f.current().library.reload());
    expect(f.requests).toHaveLength(before + 1);
    expect(fetch.mock.calls.filter(([url]) => url.endsWith('/radio-audio'))).toHaveLength(0); hook.unmount();
  });

  test.each([0, VOICE_SELECTION_TIMEOUT_MS + 1])('successful install after %sms remains COMPLETE while preview uncertainty stays sticky', async delay => {
    jest.useFakeTimers(); const f = fixture();
    f.intercept = () => { f.intercept = null; return Promise.reject(new TypeError('lost selection')); };
    const hook = f.mountHook(); await act(async () => { await Promise.resolve(); });
    expect(f.current().selectionSync.status).toBe('unknown');
    let finish, install;
    f.importing = () => new Promise(resolve => { finish = () => resolve(reply({ imported: { key: 'successful@1' } })); });
    act(() => { install = f.current().library.install('synthetic'); });
    await act(async () => { jest.advanceTimersByTime(delay); });
    expect(f.current().library.operation).toMatchObject({ kind: 'install', state: 'RUNNING', stage: 'checking' });
    await act(async () => { finish(); await install; });
    expect(f.current().library.operation).toMatchObject({ kind: 'install', state: 'COMPLETE', imported: { key: 'successful@1' } });
    expect(f.current().selectionSync.status).toBe('unknown'); expect(f.current().voiceSelectionReady).toBe(false);
    hook.unmount();
  });

  test('selected removal plus latest-game transition drains only one final target after raw removal', async () => {
    const f = fixture({ [IR]: { voice_packs: { coach: 'removed-v2@1' } }, [LMU]: { voice: 'Aoede', voice_packs: { strategy: 'L@1' } } });
    const hook = f.mountHook(); await ready(f);
    const fetchBefore = global.fetch; let finish, removal;
    global.fetch = jest.fn((url, opts) => url.endsWith('/remove')
      ? new Promise(resolve => { finish = async () => resolve(await fetchBefore(url, opts)); }) : fetchBefore(url, opts));
    act(() => { removal = f.current().library.remove('removed-v2@1', false); });
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    await act(async () => f.setGame({ selectedGame: 'iracing', activeGame: 'iracing' }));
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    expect(f.requests).toHaveLength(1);
    await act(async () => { await finish(); await removal; }); await ready(f);
    expect(f.requests).toHaveLength(2); expect(f.server).toEqual({ voice: 'Aoede', packs: { strategy: 'L@1' } });
    f.rerender(); await act(async () => { await Promise.resolve(); }); expect(f.requests).toHaveLength(2);
    hook.unmount();
  });

  test.each([500, 'transport'])('plan-only transition failure %s has a real UI recovery without changing policy', async failure => {
    const f = fixture({ [LMU]: { voice: 'Aoede' } }); f.options = { racePlanEnabled: true, specialists: true };
    const onToggle = jest.fn();
    const Host = () => {
      const spotter = useSpotter(f.api, f.audio, f.options); f.current = () => spotter;
      return <PitWall enabled preferences={{ level: 'all', alerts: {} }} onToggle={onToggle} onChange={jest.fn()} spotter={spotter} />;
    };
    const view = render(<f.wrapper><Host /></f.wrapper>);
    f.rerender = () => view.rerender(<f.wrapper><Host /></f.wrapper>); await ready(f);
    const before = WebSocket.mock.calls.length;
    f.intercept = (_call, complete) => { f.intercept = null; return failure === 'transport'
      ? Promise.reject(new TypeError('lost plan transition')) : Promise.resolve(complete(500)); };
    await act(async () => f.setGame({ selectedGame: 'lmu', activeGame: 'lmu' }));
    await waitFor(() => expect(f.current().selectionSync.status).toBe(failure === 'transport' ? 'unknown' : 'error'));
    expect(f.options.racePlanEnabled).toBe(true); expect(f.current().enabled).toBe(false);
    expect(f.current().error).toBeTruthy(); expect(WebSocket).toHaveBeenCalledTimes(before);
    expect(screen.getByText('기본 보고 연결을 준비하지 못했습니다. 다시 준비해 주세요.')).toBeInTheDocument();
    expect(screen.queryByText(/자동 보고 활성 · 진행 중인 Race 세션 대기/)).not.toBeInTheDocument();
    const count = f.requests.length; f.holdNext();
    fireEvent.click(screen.getByRole('button', { name: '기본 보고 연결 다시 준비' }));
    await waitFor(() => expect(f.held).toHaveLength(1));
    expect(screen.getByText('기본 보고 연결을 준비하고 있습니다.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '기본 보고 연결 다시 준비' })).not.toBeInTheDocument();
    await act(async () => f.held[0].finish());
    await waitFor(() => expect(f.current().streamSync).toBeNull());
    expect(f.requests).toHaveLength(count + 1); expect(f.current().voiceSelectionReady).toBe(failure !== 'transport');
    expect(WebSocket).toHaveBeenCalledTimes(before + 1); expect(f.current().enabled).toBe(false);
    expect(f.requests.filter(r => r.url.endsWith('/prepare'))).toHaveLength(0); expect(onToggle).not.toHaveBeenCalled(); view.unmount();
  });

  test('active unrelated removal reconfirms settings without preparing, reconnecting or dropping left safety', async () => {
    const f = fixture(); const hook = f.mountHook(); await ready(f);
    await act(async () => f.current().toggle());
    const socket = WebSocket.mock.results[0].value, count = f.requests.length;
    const cancels = f.audio.cancelPriority.mock.calls.length;
    await act(async () => f.current().library.remove('unselected-v2@1', false)); await ready(f);
    expect(f.requests).toHaveLength(count + 1); expect(f.requests.at(-1).url).toMatch(/settings$/);
    expect(f.requests.filter(r => r.url.endsWith('/prepare'))).toHaveLength(1);
    expect(WebSocket).toHaveBeenCalledTimes(1); expect(socket.close).not.toHaveBeenCalled();
    expect(f.audio.cancelPriority).toHaveBeenCalledTimes(cancels); await safetyLeft(f); hook.unmount();
  });

  test.each(['import', 'upload', 'remove'])('%s transport failure has operation-specific selection uncertainty', async kind => {
    const f = fixture(); const hook = f.mountHook(); await ready(f);
    const before = f.requests.length;
    let xhr, operation;
    if (kind === 'upload') {
      global.XMLHttpRequest = jest.fn(() => { xhr = { open: jest.fn(), setRequestHeader: jest.fn(), upload: {}, send: jest.fn() }; return xhr; });
      act(() => { operation = f.current().library.install('', new File(['sample'], 'pack.zip')); });
    } else {
      const fetchBefore = fetch;
      global.fetch = jest.fn((url, opts) => url.endsWith(`/${kind}`) ? Promise.reject(new TypeError('transport lost')) : fetchBefore(url, opts));
      act(() => { operation = kind === 'remove' ? f.current().library.remove('unselected-v2@1', false) : f.current().library.install('synthetic'); });
    }
    await act(async () => { xhr?.onerror(); await expect(operation).rejects.toThrow(kind === 'upload' ? '연결' : 'transport lost'); });
    expect(f.current().voiceSelectionReady).toBe(kind !== 'remove');
    expect(f.current().selectionSync.status).toBe(kind === 'remove' ? 'unknown' : 'ready');
    expect(f.current().library.operation).toMatchObject({ kind: kind === 'remove' ? 'remove' : 'install', state: 'FAILED' });
    expect(f.requests).toHaveLength(before); expect(f.server.packs).toEqual({}); hook.unmount();
  });
});
