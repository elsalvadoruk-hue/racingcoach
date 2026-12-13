import { createVoiceMutationLane, VOICE_SELECTION_TIMEOUT_MS } from './voiceMutationLane';

const originalFetch = global.fetch;
const flush = async () => { for (let i = 0; i < 8; i += 1) await Promise.resolve(); };
afterEach(() => { global.fetch = originalFetch; jest.useRealTimers(); });

test('a released owner cannot let a new game overtake its raw server mutation', async () => {
  const lane = createVoiceMutationLane(), old = {}, current = {}, order = [];
  let finish, server;
  const first = lane.schedule(old, () => new Promise(resolve => { finish = () => { server = 'A'; order.push('A'); resolve(); }; }));
  await flush(); lane.release(old);
  const next = lane.schedule(current, async () => { server = 'B'; order.push('B'); });
  await flush(); expect(order).toEqual([]);
  finish(); await first; await next;
  expect(order).toEqual(['A', 'B']); expect(server).toBe('B');
});

test('one latest automatic target replaces unsent work and release cancels only that owner', async () => {
  const lane = createVoiceMutationLane(), owner = {}, seen = [];
  let finish;
  const install = lane.run('install', () => new Promise(resolve => { finish = resolve; }));
  await flush();
  const b = lane.schedule(owner, async () => seen.push('B'));
  const a = lane.schedule(owner, async () => seen.push('A'));
  expect(await b).toEqual({ cancelled: true });
  lane.release({}); finish(); await install; await a;
  expect(seen).toEqual(['A']);
});

test('60 seconds changes the display but never releases raw ownership or sends a queued mutation', async () => {
  jest.useFakeTimers();
  const lane = createVoiceMutationLane(); let finish, second = false;
  const first = lane.run('selection', () => new Promise(resolve => { finish = resolve; }));
  await flush();
  const next = lane.schedule({}, async () => { second = true; });
  jest.advanceTimersByTime(VOICE_SELECTION_TIMEOUT_MS);
  expect(lane.snapshot()).toMatchObject({ busy: true, delayed: true, uncertain: false });
  expect(second).toBe(false);
  finish(); await first; await next;
  expect(lane.snapshot()).toMatchObject({ busy: false, delayed: false, uncertain: false });
});

test('a rejected transport permanently taints preview confirmation but does not block later mutations', async () => {
  const lane = createVoiceMutationLane();
  global.fetch = jest.fn().mockRejectedValueOnce(new TypeError('network lost')).mockResolvedValue({ status: 200, ok: true });
  await expect(lane.run('selection', () => lane.request('/settings', {}))).rejects.toThrow('network lost');
  await lane.run('selection', () => lane.request('/settings', {}));
  await lane.run('install', async () => {});
  expect(lane.snapshot()).toMatchObject({ busy: false, uncertain: true });
});

test.each([422, 500, 200])('HTTP %s with a failed body is terminal, not a lost transport', async status => {
  const lane = createVoiceMutationLane();
  global.fetch = jest.fn(async () => ({ status, ok: status === 200, json: async () => { throw Error('bad body'); } }));
  await expect(lane.run('selection', async () => (await lane.request('/settings', {})).json())).rejects.toThrow('bad body');
  expect(lane.snapshot()).toMatchObject({ busy: false, uncertain: false });
  await lane.run('selection', async () => {});
});

test('explicit remove/install cannot pass a synchronous selection reservation', async () => {
  const lane = createVoiceMutationLane(); let finish;
  const first = lane.run('selection', () => new Promise(resolve => { finish = resolve; }));
  const action = jest.fn();
  await expect(lane.run('remove', action)).rejects.toThrow('진행 중');
  await expect(lane.run('install', action)).rejects.toThrow('진행 중');
  await flush(); finish(); await first;
  expect(action).not.toHaveBeenCalled();
});
