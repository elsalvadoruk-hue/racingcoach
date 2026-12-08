import fs from 'fs';
import path from 'path';

function processor(){
 let Processor;
 class Base{constructor(){this.port={postMessage:jest.fn()};}}
 const source=fs.readFileSync(path.join(process.cwd(),'public/voice-capture-worklet.js'),'utf8');
 // Exercise the shipping worklet protocol without opening an audio device.
 new Function('AudioWorkletProcessor','registerProcessor',source)(Base,(_name,value)=>{Processor=value;});
 return new Processor();
}

test('the worklet tags copied samples with each new capture and preserves finish acknowledgement order',()=>{
 const worklet=processor(),source=new Float32Array([.2,.4]);
 worklet.port.onmessage({data:{recording:true,capture_id:1}});worklet.process([[source]]);
 worklet.port.onmessage({data:{recording:false,type:'finish',id:1}});
 worklet.process([[source]]);
 worklet.port.onmessage({data:{recording:true,capture_id:2}});worklet.process([[source]]);
 const [first,ack,next]=worklet.port.postMessage.mock.calls.map(([value])=>value);
 expect(first).toMatchObject({type:'samples',capture_id:1});expect(first.samples).not.toBe(source);
 expect(ack).toEqual({type:'stopped',id:1});expect(next.capture_id).toBe(2);
});

test('an older running page continues to receive its original Float32Array protocol',()=>{
 const worklet=processor();
 worklet.port.onmessage({data:{recording:true}});worklet.process([[new Float32Array(128)]]);
 expect(worklet.port.postMessage.mock.calls[0][0]).toBeInstanceOf(Float32Array);
});
