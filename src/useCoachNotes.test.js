import React from 'react';
import {act, renderHook} from '@testing-library/react';
import useCoachNotes from './useCoachNotes';

const note = (id, reply='old') => ({id, reply, context:{}});
const response = notes => ({ok:true,json:async()=>({notes})});
beforeEach(()=>{global.fetch=jest.fn();});
afterEach(()=>{jest.useRealTimers();});

test('a refresh keeps a newer delivery acknowledgement for the same note',async()=>{
  let resolve, pending;
  global.fetch.mockImplementation(()=>new Promise(done=>{resolve=done;}));
  const {result}=renderHook(()=>useCoachNotes('http://test'));
  act(()=>result.current[1]([note('one')]));
  act(()=>{pending=result.current[2]();});
  act(()=>result.current[1](rows=>rows.map(row=>({...row,reply:'delivered'}))));
  await act(async()=>{resolve(response([note('one'),note('two')]));await pending;});
  expect(result.current[0]).toEqual([note('one','delivered'),note('two')]);
});

test('an authoritative empty response clears unchanged notes and failure permits retry',async()=>{
  global.fetch.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(response([]));
  const {result}=renderHook(()=>useCoachNotes('http://test'));
  act(()=>result.current[1]([note('one')]));
  await act(async()=>{await expect(result.current[2]()).rejects.toThrow('offline');});
  expect(result.current[0]).toEqual([note('one')]);
  await act(async()=>result.current[2]());
  expect(result.current[0]).toEqual([]);
});

test('acknowledging an older note during refresh preserves newest-first history order',async()=>{
  let resolve,pending;
  const newer={...note('newer'),created_at:20}, older={...note('older'),created_at:10};
  global.fetch.mockImplementation(()=>new Promise(done=>{resolve=done;}));
  const {result}=renderHook(()=>useCoachNotes('http://test'));
  act(()=>result.current[1]([newer,older]));
  act(()=>{pending=result.current[2]();});
  act(()=>result.current[1](rows=>rows.map(row=>row.id==='older'?{...row,reply:'delivered'}:row)));
  await act(async()=>{resolve(response([newer,older]));await pending;});
  expect(result.current[0]).toEqual([newer,{...older,reply:'delivered'}]);
});

test('a response from before unmount cannot change its disposed note state',async()=>{
  let resolve,pending;
  global.fetch.mockImplementation(()=>new Promise(done=>{resolve=done;}));
  const {result,unmount}=renderHook(()=>useCoachNotes('http://test'),{wrapper:React.StrictMode});
  act(()=>{pending=result.current[2]();});
  unmount();
  await act(async()=>{resolve(response([note('late')]));await pending;});
  expect(result.current[0]).toEqual([]);
});

test('a stalled history request times out, permits retry and ignores its late snapshot',async()=>{
  jest.useFakeTimers();
  let late,pending;
  global.fetch.mockImplementationOnce(()=>new Promise(resolve=>{late=resolve;})).mockResolvedValueOnce(response([note('fresh')]));
  const {result}=renderHook(()=>useCoachNotes('http://test'));
  act(()=>{pending=result.current[2]().catch(error=>error);});
  await act(async()=>jest.advanceTimersByTime(10000));
  expect(await Promise.race([pending,Promise.resolve('still-pending')])).toBeInstanceOf(Error);
  await act(async()=>result.current[2]());
  await act(async()=>{late(response([note('late')]));});
  expect(result.current[0]).toEqual([note('fresh')]);
});
