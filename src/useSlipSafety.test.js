import {act,renderHook} from '@testing-library/react';
import useSlipSafety,{readSlipSafety} from './useSlipSafety';

const originalFetch=global.fetch;
let visible,focused,audio,urgent,posts,tokenIndex;
const defaults=()=>({apiBase:'http://test',enabled:true,game:'iracing',runId:'run-one',connected:true,
  cloudPhase:'idle',localPhase:'idle',dialoguePending:false,localPreparing:false,standby:false,
  audioBusy:()=>audio,isPriorityBlocked:()=>urgent,isPlaying:false,spotterPreparing:false});
const response=value=>Promise.resolve({ok:true,json:async()=>value});
beforeEach(()=>{
  jest.useFakeTimers();visible='visible';focused=false;audio=false;urgent=false;posts=[];tokenIndex=0;
  jest.spyOn(document,'visibilityState','get').mockImplementation(()=>visible);
  jest.spyOn(document,'hasFocus').mockImplementation(()=>focused);
  global.fetch=jest.fn((url,options)=>{
    const body=JSON.parse(options.body);posts.push({url,body,options});
    return response(url.endsWith('/claim')?{token:(++tokenIndex).toString(16).padStart(32,'0')}
      :url.endsWith('/release')?{released:true}:{accepted:true});
  });
});
afterEach(()=>{global.fetch=originalFetch;jest.restoreAllMocks();jest.useRealTimers();});
const flush=()=>act(async()=>{await Promise.resolve();await Promise.resolve();});
const observed=()=>posts.filter(item=>item.url.endsWith('/observe')).at(-1)?.body;

test('after background suspension reclaim before observing and include current busy state',async()=>{
  visible='hidden';
  const view=renderHook(props=>useSlipSafety(props),{initialProps:defaults()});
  await flush();
  const old=observed();
  jest.setSystemTime(Date.now()+30000);
  audio=true;
  view.rerender({...defaults(),isPlaying:true});await flush();
  expect(posts.slice(-2).map(x=>x.url.split('/').at(-1))).toEqual(['claim','observe']);
  expect(observed().token).not.toBe(old.token);
  expect(observed().audio_idle).toBe(false);
  expect(posts.some(item=>item.url.endsWith('/release'))).toBe(false);
});

test('same-token renewal uses the server duration and never rewinds sequence',async()=>{
  global.fetch.mockImplementation((url,options)=>{
    posts.push({url,body:JSON.parse(options.body),options});
    return response(url.endsWith('/claim')?{token:'a'.repeat(32),expires_ms:2000}:{accepted:true,expires_ms:700});
  });
  renderHook(()=>useSlipSafety(defaults()));await flush();
  const old=observed();
  jest.setSystemTime(Date.now()+710);
  await act(async()=>window.dispatchEvent(new Event('focus')));
  expect(posts.filter(item=>item.url.endsWith('/claim'))).toHaveLength(2);
  expect(observed().sequence).toBeGreaterThan(old.sequence);
});

test('missing browser capability makes no requests and unknown audio/focus never becomes idle',async()=>{
  renderHook(()=>useSlipSafety({...defaults(),enabled:false}));await flush();
  expect(posts).toHaveLength(0);
  focused=undefined;
  const value=readSlipSafety({...defaults(),audioBusy:undefined,isPriorityBlocked:()=>undefined});
  expect(value.focused).toBeNull();expect(value.audio_idle).toBeNull();expect(value.urgent_idle).toBeNull();
});

test('publishes actual state while visible and renews with increasing sequence',async()=>{
  const view=renderHook(()=>useSlipSafety(defaults()));await flush();
  expect(observed()).toMatchObject({game:'iracing',run_id:'run-one',focused:false,audio_owner:true,
    question_idle:true,audio_idle:true,urgent_idle:true});
  const before=observed().sequence;
  await act(async()=>jest.advanceTimersByTime(500));
  expect(observed().sequence).toBeGreaterThan(before);
  expect(posts.filter(item=>item.url.endsWith('/claim'))).toHaveLength(1);
  view.unmount();
  expect(posts.at(-1).url).toMatch('/release');expect(posts.at(-1).options.keepalive).toBe(true);
});

test.each(['arming','starting','recording','sending'])('local phase %s blocks questions immediately',async phase=>{
  const view=renderHook(props=>useSlipSafety(props),{initialProps:defaults()});await flush();
  view.rerender({...defaults(),localPhase:phase});await flush();
  expect(observed().question_idle).toBe(false);
});

test('cloud preparation, dialogue, output routing and urgent calls are vetoes',async()=>{
  const view=renderHook(props=>useSlipSafety(props),{initialProps:defaults()});await flush();
  view.rerender({...defaults(),cloudPhase:'arming'});await flush();expect(observed().question_idle).toBe(false);
  view.rerender({...defaults(),dialoguePending:true});await flush();expect(observed().question_idle).toBe(false);
  view.rerender({...defaults(),localPreparing:true});await flush();expect(observed().question_idle).toBe(false);
  audio=true;urgent=true;await act(async()=>jest.advanceTimersByTime(500));
  expect(observed()).toMatchObject({audio_idle:false,urgent_idle:false});
});

test('state is read again after slow claim and old idle snapshot is not sent',async()=>{
  let ready;
  global.fetch.mockImplementation((url,options)=>{
    posts.push({url,body:JSON.parse(options.body),options});
    return url.endsWith('/claim')?new Promise(resolve=>{ready=()=>resolve({ok:true,json:async()=>({token:'a'.repeat(32)})});})
      :response({accepted:true});
  });
  const view=renderHook(props=>useSlipSafety(props),{initialProps:defaults()});
  view.rerender({...defaults(),localPhase:'recording'});
  await act(async()=>ready());
  expect(observed().question_idle).toBe(false);
});

test('urgent transition replaces in-flight idle with a newer busy observation without release or backoff',async()=>{
  let finish;
  global.fetch.mockImplementation((url,options)=>{
    posts.push({url,body:JSON.parse(options.body),options});
    if(url.endsWith('/observe'))return new Promise(resolve=>{finish=()=>resolve({ok:true,json:async()=>({accepted:true})});});
    return response(url.endsWith('/claim')?{token:'a'.repeat(32)}:{released:true});
  });
  const view=renderHook(props=>useSlipSafety(props),{initialProps:defaults()});await flush();
  urgent=true;view.rerender({...defaults(),isPlaying:true});await flush();
  expect(posts.some(item=>item.url.endsWith('/release'))).toBe(false);
  expect(posts.find(item=>item.url.endsWith('/observe')).options.signal.aborted).toBe(true);
  const before=observed();
  await act(async()=>finish());await flush();
  expect(observed()).toMatchObject({token:before.token,urgent_idle:false});
  expect(observed().sequence).toBeGreaterThan(before.sequence);
  expect(posts.some(item=>item.url.endsWith('/release'))).toBe(false);
  view.unmount();
});

test('hidden companion keeps actual busy reports; standby and page exit release the token',async()=>{
  const view=renderHook(props=>useSlipSafety(props),{initialProps:defaults()});await flush();
  visible='hidden';act(()=>document.dispatchEvent(new Event('visibilitychange')));await flush();
  expect(observed().visible).toBe(false);
  audio=true;view.rerender({...defaults(),isPlaying:true,localPhase:'recording'});await flush();
  expect(observed()).toMatchObject({visible:false,audio_idle:false,question_idle:false});
  const previous=observed().sequence;
  await act(async()=>jest.advanceTimersByTime(1000));expect(observed().sequence).toBeGreaterThan(previous);
  visible='visible';act(()=>document.dispatchEvent(new Event('visibilitychange')));await flush();
  view.rerender({...defaults(),standby:true});await flush();expect(posts.at(-1).url).toMatch('/release');
  view.rerender(defaults());await flush();act(()=>window.dispatchEvent(new Event('pagehide')));await flush();
  const last=posts.length;await act(async()=>jest.advanceTimersByTime(2500));expect(posts).toHaveLength(last);
});

test('new run uses a new owner and late previous claim only releases its old token',async()=>{
  let oldReady;
  global.fetch.mockImplementation((url,options)=>{
    const body=JSON.parse(options.body);posts.push({url,body,options});
    if(url.endsWith('/claim')&&body.run_id==='run-one')return new Promise(resolve=>{
      oldReady=()=>resolve({ok:true,json:async()=>({token:'a'.repeat(32)})});});
    return response(url.endsWith('/claim')?{token:'b'.repeat(32)}:{accepted:true});
  });
  const view=renderHook(props=>useSlipSafety(props),{initialProps:defaults()});
  view.rerender({...defaults(),runId:'run-two'});await flush();
  const current=observed();await act(async()=>oldReady());
  const released=posts.at(-1).body;
  expect(released.run_id).toBe('run-one');expect(released.owner).not.toBe(current.owner);
  expect(released.token).toBe('a'.repeat(32));expect(current.run_id).toBe('run-two');
});
