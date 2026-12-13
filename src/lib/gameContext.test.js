import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { GameContext, useGameSettings } from './gameContext';
import { readGameItem, writeGameItem } from './gameStorage';

test.each([false, true])('optional memory transform preserves tuple/writers and both games (storage unavailable=%s)', unavailable => {
  localStorage.clear();
  const base = 'game-context-test';
  localStorage.setItem(base, JSON.stringify({ custom_pack: 'old@1', traffic_enabled: false }));
  const read = jest.fn(game => JSON.parse(readGameItem(base, game)) || {});
  const write = jest.fn((game, value) => writeGameItem(base, game, JSON.stringify(value)));
  let game = { selectedGame: 'iracing', activeGame: 'lmu' };
  const wrapper = ({ children }) => <GameContext.Provider value={game}>{children}</GameContext.Provider>;
  const view = renderHook(() => useGameSettings(read, write), { wrapper });
  expect(view.result.current[0]).toEqual({ custom_pack: 'old@1', traffic_enabled: false });
  expect(view.result.current[2]).toEqual(view.result.current[0]);
  const storageRead = jest.spyOn(Storage.prototype, 'getItem');
  const storageWrite = jest.spyOn(Storage.prototype, 'setItem');
  if (unavailable) {
    storageRead.mockImplementation(() => { throw Error('unavailable'); });
    storageWrite.mockImplementation(() => { throw Error('unavailable'); });
  }
  const iracingWriter = view.result.current[1];
  act(() => iracingWriter(value => ({ ...value, repeat_seconds: 5 })));
  const writesBefore = write.mock.calls.length;
  act(() => view.result.current[3](value => ({ ...value, custom_pack: null, voice_packs: {} })));
  expect(write).toHaveBeenCalledTimes(writesBefore); expect(storageRead).not.toHaveBeenCalled();
  expect(read).toHaveBeenCalledTimes(2);
  expect(view.result.current[0]).toEqual({ custom_pack: null, voice_packs: {}, traffic_enabled: false, repeat_seconds: 5 });
  expect(view.result.current[2]).toEqual({ custom_pack: null, voice_packs: {}, traffic_enabled: false });
  game = { selectedGame: 'lmu', activeGame: 'iracing' }; view.rerender();
  act(() => view.result.current[1](value => ({ ...value, voice_packs: { coach: 'old@1' } })));
  expect(view.result.current[0].voice_packs).toEqual({ coach: 'old@1' });
  expect(view.result.current[2].voice_packs).toEqual({});
  // A captured writer remains bound to its original game.
  act(() => iracingWriter(value => ({ ...value, repeat_seconds: 2 })));
  expect(view.result.current[2].repeat_seconds).toBe(2);
  expect(view.result.current[0].traffic_enabled).toBe(false);
  storageRead.mockRestore(); storageWrite.mockRestore(); view.unmount();
});
