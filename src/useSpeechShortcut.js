import { useCallback, useEffect, useRef, useState } from 'react';

export function keyboardShortcut(e) {
  if (e.repeat || ['Control','Alt','Shift','Meta','Process','Unidentified'].includes(e.key)) return null;
  const vk = e.keyCode;
  if (!vk || vk > 254) return null;
  const mods = Number(e.ctrlKey) + Number(e.altKey)*2 + Number(e.shiftKey)*4 + Number(e.metaKey)*8;
  const name = e.code?.startsWith('Numpad') ? e.code : e.key === ' ' ? 'Space' : e.key?.length === 1 ? e.key.toUpperCase() : e.key;
  return { code: 'key:'+vk+':'+mods, label:[e.ctrlKey && 'Ctrl',e.altKey && 'Alt',e.shiftKey && 'Shift',e.metaKey && 'Win',name].filter(Boolean).join('+') };
}

export default function useSpeechShortcut(apiBase, channel, enabled, onDown, onUp, onError) {
  const [config,setConfig] = useState(null);
  const code=config?.bindings?.[channel]?.code;
  const current=useRef({});
  current.current={onDown,onUp,onError,binding:config?.bindings?.[channel]};
  const refresh=useCallback(async () => {
    const response=await fetch(apiBase+'/api/live-coach/speech-shortcuts');
    const value=await response.json();
    if(!response.ok) throw Error(value.detail || '단축키 설정을 불러오지 못했습니다.');
    setConfig(value); return value;
  },[apiBase]);
  const save=async binding => {
    const latest=await refresh();
    const response=await fetch(apiBase+'/api/live-coach/speech-shortcuts',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...latest,bindings:{...latest.bindings,[channel]:binding}})});
    const value=await response.json();
    if(!response.ok) throw Error(value.detail || '단축키를 저장하지 못했습니다.');
    setConfig(value);
    window.dispatchEvent(new Event('speech-shortcuts-changed'));
  };
  useEffect(() => {
    let closed=false;
    const update=()=>refresh().catch(e=>{if(!closed) current.current.onError?.(e.message);});
    update(); window.addEventListener('speech-shortcuts-changed',update);
    return ()=>{closed=true;window.removeEventListener('speech-shortcuts-changed',update);};
  },[refresh]);
  useEffect(() => {
    if(!enabled || !code) return undefined;
    let socket,timer,closed=false,held=null,nativeReady=false,pressed=false;
    const press=(down,details)=>{
      if(pressed===down)return;
      pressed=down;
      if(down)current.current.onDown?.(details);else current.current.onUp?.(details);
    };
    function connect() {
      const url=new URL(apiBase+'/api/live-coach/speech-shortcuts/events/'+channel);
      url.protocol=url.protocol==='https:'?'wss:':'ws:';
      const candidate=new WebSocket(url);
      socket=candidate;
      const valid=()=>!closed && socket===candidate;
      candidate.onmessage=({data})=>{
        if(!valid())return;
        const event=JSON.parse(data);
        if(event.type==='ready')nativeReady=true;
        if(event.type==='ptt'){
          nativeReady=true;held=null;
          const transport=typeof event.sent_at==='number'?Date.now()-event.sent_at*1000:undefined;
          press(event.down===true,{source:'native',release:event.down===false,queue_ms:event.queue_ms,
            transport_ms:Number.isFinite(transport)&&transport>=0?transport:undefined});
        }
        if(event.error){nativeReady=false;held=null;press(false);current.current.onError?.(event.error);}
      };
      candidate.onclose=()=>{
        if(!valid())return;
        nativeReady=false;held=null;press(false);timer=setTimeout(connect,2000);
      };
      candidate.onerror=()=>candidate.close();
    }
    connect();
    function down(e) {
      if(e.defaultPrevented || /INPUT|TEXTAREA|SELECT/.test(e.target?.tagName) || e.target?.isContentEditable) return;
      const key=keyboardShortcut(e);
      if(key?.code!==current.current.binding?.code || held!==null) return;
      e.preventDefault();
      // Native input receives this key even while another app has focus. Once
      // connected, it owns both edges so DOM events/blur cannot cut it short.
      if(nativeReady)return;
      held=e.keyCode;press(true,{source:'keyboard'});
    }
    function up(e) {
      if(held!==e.keyCode) return;
      e.preventDefault(); held=null;press(false,{source:'keyboard',release:true});
    }
    const blur=()=>{if(held!==null){held=null;press(false);}};
    window.addEventListener('keydown',down);window.addEventListener('keyup',up);window.addEventListener('blur',blur);
    return ()=>{closed=true;clearTimeout(timer);socket?.close();press(false);window.removeEventListener('keydown',down);window.removeEventListener('keyup',up);window.removeEventListener('blur',blur);};
  },[apiBase,channel,enabled,code]);
  return {binding:config?.bindings?.[channel],save,refresh};
}
