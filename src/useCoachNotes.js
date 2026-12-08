import { useCallback, useEffect, useRef, useState } from 'react';

// Both history panels and automatic loading share this owner. A server snapshot
// must not replace questions or delivery acknowledgements received during its read.
export default function useCoachNotes(apiBase) {
  const [notes, renderNotes] = useState([]);
  const current = useRef([]), pending = useRef(null), source = useRef(apiBase);
  const mounted = useRef(true);
  source.current = apiBase;
  const setNotes = useCallback(update => {
    current.current = typeof update === 'function' ? update(current.current) : update;
    if (mounted.current) renderNotes(current.current);
  }, []);
  useEffect(() => {
    mounted.current = true;
    setNotes([]);
    return () => { mounted.current = false; pending.current?.controller.abort(); pending.current = null; };
  }, [apiBase, setNotes]);
  const refreshNotes = useCallback(() => {
    if (pending.current?.source === apiBase) return pending.current.promise;
    const baseline = new Map(current.current.map(note => [note.id, note]));
    const ticket = { source: apiBase, controller: new AbortController() };
    let timer;
    const promise = (async () => {
      try {
        const read = async () => {
          const response = await fetch(`${apiBase}/api/live-coach/notes`, {signal:ticket.controller.signal});
          const data = await response.json();
          if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '음성 기록을 불러오지 못했습니다.');
          return data;
        };
        const data = await Promise.race([read(), new Promise((_, reject) => {
          timer = setTimeout(() => {
            reject(new Error('음성 기록 조회 시간이 초과되었습니다. 다시 시도해 주세요.'));
            ticket.controller.abort();
          }, 10000);
        })]);
        if (!mounted.current || source.current !== apiBase || pending.current !== ticket) return;
        const changed = current.current.filter(note => baseline.get(note.id) !== note);
        const ids = new Set(changed.map(note => note.id));
        const merged = [...changed, ...(data.notes || []).filter(note => !ids.has(note.id))];
        const created = note => Number.isFinite(note.created_at) ? note.created_at : 0;
        setNotes(merged.sort((left, right) => created(right) - created(left)).slice(0, 200));
      } finally {
        clearTimeout(timer);
        if (pending.current === ticket) pending.current = null;
      }
    })();
    ticket.promise = promise;
    pending.current = ticket;
    return promise;
  }, [apiBase, setNotes]);
  return [notes, setNotes, refreshNotes];
}
