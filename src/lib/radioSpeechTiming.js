import { DEFAULT_RATE, MULTIPART_DEFAULT_RATE, RATE_MIN, RATE_MAX } from '../voiceAudio';

// Match useAudioOutput's absolute rate selection, including its clamp/rounding.
export function speechPlaybackRate(event, audio, playback = {}) {
  if (event.key === 'formation_brief') return DEFAULT_RATE;
  const multipart = Array.isArray(audio) && audio.length > 1;
  const value = multipart ? playback.rate : event.engineer === 'spotter' ? playback.spotterRate : playback.pitwallRate;
  const fallback = multipart ? MULTIPART_DEFAULT_RATE : DEFAULT_RATE;
  return typeof value === 'number' && Number.isFinite(value)
    ? Math.round(Math.max(RATE_MIN, Math.min(RATE_MAX, value)) * 100) / 100 : fallback;
}

export function selectedAudioTiming(timing, audio) {
  const parts = Array.isArray(audio) ? audio : [audio];
  if (timing?.version !== 1 || timing.basis !== 'selected_audio_bytes' || !parts.length || parts.length > 32
    || parts.some(part => typeof part !== 'string' || !part)
    || !Array.isArray(timing.part_seconds) || timing.part_seconds.length !== parts.length
    || !Array.isArray(timing.part_sha256) || timing.part_sha256.length !== parts.length
    || timing.part_seconds.some(value => !Number.isFinite(value) || value <= 0 || value > 120)
    || timing.part_sha256.some(value => typeof value !== 'string' || !/^[a-f0-9]{64}$/.test(value))) return null;
  const duration = timing.part_seconds.reduce((sum, value) => sum + value, 0);
  return Number.isFinite(timing.duration_s) && Math.abs(duration - timing.duration_s) <= .001
    ? { duration, parts: parts.length } : null;
}

export function radioSpeechBudget(event, prepared, playback, rateOverride) {
  // Side calls use their independent priority-3 path. Safety radio also may
  // interrupt: a complete-sentence window must never block priority 2/3.
  if (event.priority >= 2) return null;
  const measured = selectedAudioTiming(prepared?.audioTiming, prepared?.audio);
  if (measured) {
    const rate = rateOverride ?? speechPlaybackRate(event, prepared.audio, playback);
    // There is no deliberate inter-part gap or overlap in useAudioOutput.
    // Keep a small transition reserve plus the existing half-second margin.
    return measured.duration / rate + .05 * (measured.parts - 1) + .5;
  }
  if (event.key === 'straight_brief') return undefined;
  const estimates = [event.speech_required_s, prepared?.speechRequiredS].filter(Number.isFinite);
  return estimates.length ? Math.max(...estimates) : undefined;
}

export function straightSpeechFits(sample, required, receivedAgeS = 0) {
  const sourceAge = sample?.source_age_s;
  const age = sourceAge + receivedAgeS;
  const windows = [sample?.workload_in_s];
  if (sample && Object.hasOwn(sample, 'corner_in_s')) windows.push(sample.corner_in_s);
  return Number.isFinite(required) && required > 0 && Number.isFinite(sourceAge) && sourceAge >= 0
    && Number.isFinite(receivedAgeS) && receivedAgeS >= 0 && age < .5
    && windows.every(Number.isFinite) && Math.min(...windows) - age >= required;
}

// A new WebSocket envelope around the same telemetry sample cannot make it
// fresh. Charge the age of that sample and the selected audio's full duration.
export function controlSpeechFits(event, prepared, live, approach, now, playback, rate) {
  const timing = selectedAudioTiming(prepared?.audioTiming, prepared?.audio);
  const received = (now - approach?.receivedAt) / 1000;
  if (!timing || timing.parts !== event.control_parts || prepared?.droppedParts
    || !live?.connected || !live.quiet || approach?.run !== event.run_id || live.run_id !== event.run_id
    || approach?.at !== live.session_time || !Number.isFinite(live.session_time)
    || ![received, approach?.transportAge, live.source_age_s].every(n => Number.isFinite(n) && n >= 0)
    || received + approach.transportAge + live.source_age_s >= .5) return false;
  if (event.control_window === 'pit') return event.key === 'control_abs_wet_map';
  if (event.control_window !== 'straight' || !approach.advancing) return false;
  const duration = radioSpeechBudget(event, prepared, playback, rate);
  const limit = Object.hasOwn(live, 'control_workload_in_s') ? live.control_workload_in_s : live.workload_in_s;
  return Number.isFinite(duration) && duration > 0
    && Number.isFinite(limit) && limit - (received + approach.transportAge + live.source_age_s) >= duration + 3.5
    && straightSpeechFits(live, duration + 3.5, received + approach.transportAge);
}
