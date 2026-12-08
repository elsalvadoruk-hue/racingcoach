import {act,fireEvent,renderHook,waitFor} from '@testing-library/react';
import useSpeechShortcut from './useSpeechShortcut';
let config,sockets;
beforeEach(()=>{
 config={revision:0,bindings:{local:{code:'key:118:1',label:'Ctrl+F7'},cloud:{code:'key:119:0',label:'F8'}}};sockets=[];
 global.fetch=jest.fn(async(url,options)=>{if(options?.body)config=JSON.parse(options.body);return {ok:true,json:async()=>config};});
 global.WebSocket=class {constructor(url){this.url=url;sockets.push(this);}close(){}};
});
test('no input pump when off and local/cloud events remain separate',async()=>{
 const down=jest.fn(),up=jest.fn();
 const view=renderHook(({enabled})=>useSpeechShortcut('http://localhost:24158','local',enabled,down,up),{initialProps:{enabled:false}});
 await waitFor(()=>expect(view.result.current.binding?.label).toBe('Ctrl+F7'));
 expect(sockets).toHaveLength(0);
 view.rerender({enabled:true});
 expect(String(sockets[0].url)).toContain('/events/local');
 fireEvent.keyDown(window,{key:'F7',code:'F7',keyCode:118,ctrlKey:true});
 fireEvent.keyDown(window,{key:'F7',code:'F7',keyCode:118,ctrlKey:true,repeat:true});
 fireEvent.keyUp(window,{key:'Control',keyCode:17});
 expect(down).toHaveBeenCalledTimes(1);expect(up).not.toHaveBeenCalled();
 fireEvent.keyUp(window,{key:'F7',keyCode:118});
 expect(up).toHaveBeenCalledTimes(1);
 fireEvent.keyDown(window,{key:'F8',code:'F8',keyCode:119});
 expect(down).toHaveBeenCalledTimes(1);
});

test('native press forwards queue and transport evidence without its binding or device identity',async()=>{
 const down=jest.fn();
 renderHook(()=>useSpeechShortcut('http://localhost:24158','local',true,down));
 await waitFor(()=>expect(sockets).toHaveLength(1));
 act(()=>sockets[0].onmessage({data:JSON.stringify({type:'ptt',down:true,queue_ms:12,
  sent_at:Date.now()/1000-.025,deviceId:'private-device'})}));
 expect(down).toHaveBeenCalledWith(expect.objectContaining({source:'native',queue_ms:12,transport_ms:expect.any(Number)}));
 expect(JSON.stringify(down.mock.calls)).not.toContain('private-device');
});
test('changing one shortcut preserves the other and empty binding creates no socket',async()=>{
 const view=renderHook(()=>useSpeechShortcut('http://localhost:24158','local',true));
 await waitFor(()=>expect(view.result.current.binding).toBeTruthy());
 await act(async()=>view.result.current.save(null));
 expect(config.bindings.cloud.label).toBe('F8');
 expect(config.bindings.local).toBeNull();
 expect(sockets).toHaveLength(1);
});

test('native shortcut owns the press while DOM keys and window blur cannot finish it',async()=>{
 const down=jest.fn(),up=jest.fn();
 renderHook(()=>useSpeechShortcut('http://localhost:24158','local',true,down,up));
 await waitFor(()=>expect(sockets).toHaveLength(1));
 const message=value=>act(()=>sockets[0].onmessage({data:JSON.stringify(value)}));
 message({type:'ready'});
 fireEvent.keyDown(window,{key:'F7',code:'F7',keyCode:118,ctrlKey:true});
 expect(down).not.toHaveBeenCalled();
 message({type:'ptt',down:true});message({type:'ptt',down:true});
 fireEvent.blur(window);
 fireEvent.keyUp(window,{key:'F7',keyCode:118});
 expect(down).toHaveBeenCalledTimes(1);expect(up).not.toHaveBeenCalled();
 message({type:'ptt',down:false});message({type:'ptt',down:false});
 expect(up).toHaveBeenCalledTimes(1);
});

test('native wheel events work without browser focus and stop when disabled',async()=>{
 config.bindings.local={code:'hid:'+'a'.repeat(24)+':b3',label:'wheel 3'};
 const down=jest.fn(),up=jest.fn();
 const view=renderHook(({enabled})=>useSpeechShortcut('http://localhost:24158','local',enabled,down,up),{initialProps:{enabled:true}});
 await waitFor(()=>expect(sockets).toHaveLength(1));
 const message=value=>act(()=>sockets[0].onmessage({data:JSON.stringify(value)}));
 message({type:'ready'});fireEvent.blur(window);message({type:'ptt',down:true});
 expect(down).toHaveBeenCalledTimes(1);
 view.rerender({enabled:false});
 expect(up).toHaveBeenCalledTimes(1);
 message({type:'ptt',down:true});
 expect(down).toHaveBeenCalledTimes(1);
});

test('native disconnect releases once and restores focused-page keyboard fallback',async()=>{
 const down=jest.fn(),up=jest.fn();
 renderHook(()=>useSpeechShortcut('http://localhost:24158','local',true,down,up));
 await waitFor(()=>expect(sockets).toHaveLength(1));
 act(()=>sockets[0].onmessage({data:JSON.stringify({type:'ready'})}));
 act(()=>sockets[0].onmessage({data:JSON.stringify({type:'ptt',down:true})}));
 act(()=>sockets[0].onclose());
 expect(up).toHaveBeenCalledTimes(1);
 fireEvent.keyDown(window,{key:'F7',code:'F7',keyCode:118,ctrlKey:true});
 expect(down).toHaveBeenCalledTimes(2);
 fireEvent.blur(window);
 expect(up).toHaveBeenCalledTimes(2);
});

test('browser press hands over to native events without duplicate callbacks',async()=>{
 const down=jest.fn(),up=jest.fn();
 renderHook(()=>useSpeechShortcut('http://localhost:24158','local',true,down,up));
 await waitFor(()=>expect(sockets).toHaveLength(1));
 fireEvent.keyDown(window,{key:'F7',code:'F7',keyCode:118,ctrlKey:true});
 act(()=>sockets[0].onmessage({data:JSON.stringify({type:'ptt',down:true})}));
 fireEvent.blur(window);
 expect(down).toHaveBeenCalledTimes(1);expect(up).not.toHaveBeenCalled();
 act(()=>sockets[0].onmessage({data:JSON.stringify({type:'ptt',down:false})}));
 expect(up).toHaveBeenCalledTimes(1);
});
