/* Audio stays in memory until an explicit push-to-talk recording is submitted. */
class VoiceCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.recording = false;
    this.port.onmessage = ({ data }) => {
      this.recording = Boolean(data.recording);
      if(data.recording)this.captureId=data.capture_id;
      // Messages from this port retain order: every already captured buffer
      // arrives before this acknowledgement.
      if (data.type === 'finish') this.port.postMessage({ type: 'stopped', id: data.id });
    };
  }
  process(inputs) {
    const channel = inputs[0]?.[0];
    if (this.recording && channel) {
      const samples=channel.slice();
      // Older running pages keep their existing untagged protocol.
      this.port.postMessage(this.captureId===undefined?samples:{type:'samples',capture_id:this.captureId,samples});
    }
    return true;
  }
}
registerProcessor('voice-capture', VoiceCaptureProcessor);
