import { useCallback, useEffect, useRef } from 'react';
import packageInfo from '../package.json';
import { runningClientAsset } from './lib/clientAsset';

// Keep page-local totals scoped to the originating drive, even across batches.
function countForRun(counts, event, field) {
  const run = event.run_id || '';
  if (!counts.has(run)) {
    if (counts.size >= 32) counts.delete(counts.keys().next().value);
    counts.set(run, { diagnostics_dropped: 0, diagnostics_unconfirmed: 0 });
  }
  counts.get(run)[field] += 1;
}

const needsImmediateReceipt = ({ key, status, dropped_parts: dropped }) =>
  (key === 'reentry_approach' && !dropped && (status === 'started' || status === 'completed'))
  // A countdown is worded again unless the server knows that it is already being heard.
  || (status === 'started' && /^(control_|setup_|(time|laps)_\d)/.test(key || ''))
  || (status === 'completed' && !dropped && (key === 'traffic_faster_behind' || key === 'traffic_slower_ahead' || key?.startsWith('catch_')));

// Batched independently from the audio path; no recordings or credentials.
export default function useRadioDiagnostics(apiBase) {
  const queue = useRef([]);
  const totals = useRef(new Map());
  const shadowQueue = useRef([]);
  const ovalQueue = useRef([]);
  const notifyShadow = useRef(null);
  const notifyReceipt = useRef(null);
  const record = useCallback((event, status, reason = '') => {
    const asset = runningClientAsset();
    queue.current.push({ ...event, frontend_version: packageInfo.version,
      ...(asset ? { frontend_asset: asset } : {}), status, reason, at: Date.now() / 1000 });
    if (queue.current.length > 512) countForRun(totals.current, queue.current.shift(), 'diagnostics_dropped');
    if (needsImmediateReceipt({ ...event, status })) notifyReceipt.current?.();
  }, []);
  const lastPathFlush = useRef(null);
  record.observePath = useCallback((observation, reason) => {
    record(observation, 'observed', reason);
    // Background tabs can suspend the interval while socket frames still
    // arrive. Wake the existing single writer, coalescing bursts.
    const now = Date.now();
    if (lastPathFlush.current === null || now < lastPathFlush.current || now - lastPathFlush.current >= 1000) {
      lastPathFlush.current = now;
      notifyReceipt.current?.();
    }
  }, [record]);
  const observeBanter = useCallback((observation) => {
    shadowQueue.current.push(observation);
    if (shadowQueue.current.length > 64) shadowQueue.current.shift();
    notifyShadow.current?.();
  }, []);
  record.observeBanter = observeBanter;
  record.observeOval = useCallback((observation) => {
    ovalQueue.current.push(observation);
    if (ovalQueue.current.length > 64) ovalQueue.current.shift();
    notifyShadow.current?.();
  }, []);
  useEffect(() => {
    let running = false;
    let urgent = false;
    const flush = async (keepalive = false) => {
      if (running || (!queue.current.length && !shadowQueue.current.length && !ovalQueue.current.length)) return;
      running = true;
      const events = queue.current.splice(0, 64);
      const reported = new Set();
      events.forEach((event, i) => {
        const run = event.run_id || '';
        if (reported.has(run)) return;
        reported.add(run);
        events[i] = { ...event, diagnostics_dropped: 0, ...totals.current.get(run) };
      });
      const banter = shadowQueue.current.splice(0, 16);
      const oval = ovalQueue.current.splice(0, 16);
      const backlog = queue.current.length > 0;
      urgent = false;
      let succeeded = false;
      const controller = new AbortController();
      let timer;
      try {
        const request = fetch(`${apiBase}/api/live-coach/radio-delivery`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ events, ...(banter.length ? { banter } : {}), ...(oval.length ? { oval } : {}) }), keepalive, signal: controller.signal,
        });
        // A hung write must not hold newer receipts indefinitely. The server
        // may already have applied this batch, so don't replay an unknown ACK.
        const timeout = new Promise(resolve => {
          timer = setTimeout(() => { resolve(null); controller.abort(); }, 1500);
        });
        const response = await Promise.race([request, timeout]);
        if (controller.signal.aborted) {
          events.forEach(event => countForRun(totals.current, event, 'diagnostics_unconfirmed'));
          return;
        }
        if (response.status === 422) {
          // FastAPI rejects the entire request before storage. Keep all rows except the named invalid ones.
          const { detail } = await Promise.race([response.json(), timeout]) || {};
          if (Array.isArray(detail)) {
            for (const [name, rows] of [['events', events], ['banter', banter], ['oval', oval]]) {
              const invalid = new Set(detail.filter(({ loc }) => loc?.[0] === 'body' && loc[1] === name).map(({ loc }) => loc[2]));
              for (let i = rows.length - 1; i >= 0; i--) {
                if (!invalid.has(i)) continue;
                if (name === 'events') countForRun(totals.current, rows[i], 'diagnostics_dropped');
                rows.splice(i, 1);
              }
            }
          }
        }
        if (!response.ok) throw new Error('log unavailable');
        succeeded = true;
      } catch {
        queue.current.unshift(...events);
        while (queue.current.length > 512) countForRun(totals.current, queue.current.shift(), 'diagnostics_dropped');
        shadowQueue.current.unshift(...banter); shadowQueue.current = shadowQueue.current.slice(-64);
        ovalQueue.current.unshift(...oval); ovalQueue.current = ovalQueue.current.slice(-64);
      }
      finally {
        clearTimeout(timer);
        running = false;
        if ((succeeded || controller.signal.aborted) && (urgent || backlog || shadowQueue.current.length || ovalQueue.current.length)) flush();
      }
    };
    notifyReceipt.current = () => { urgent = true; flush(); };
    notifyShadow.current = () => flush();
    const timer = setInterval(() => flush(), 1000);
    const leaving = () => flush(true);
    window.addEventListener('pagehide', leaving);
    return () => { notifyReceipt.current = null; notifyShadow.current = null; clearInterval(timer); window.removeEventListener('pagehide', leaving); flush(true); };
  }, [apiBase]);
  return record;
}
