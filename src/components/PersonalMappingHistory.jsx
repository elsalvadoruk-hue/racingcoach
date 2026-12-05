import React, {useEffect, useRef, useState} from 'react';
import {Trash2} from 'lucide-react';
import {localSpeechRequest} from '../useLocalSpeech';
import {Button} from './ui/button';
import {Input} from './ui/input';
import {Badge} from './ui/badge';
import {ToggleGroup, ToggleGroupItem} from './ui/toggle-group';
import {Alert, AlertDescription} from './ui/alert';
import {Empty, EmptyDescription, EmptyHeader, EmptyTitle} from './ui/empty';

function mappedText(text, recognition) {
  const matches = recognition?.mapping_matches || recognition?.personal_mapping?.matches || [];
  if (!matches.length) return text;
  const parts = [];
  let cursor = 0;
  matches.forEach((match, index) => {
    const source = match?.from;
    if (!source) return;
    const start = text.indexOf(source, cursor);
    if (start < 0) return;
    if (start > cursor) parts.push(text.slice(cursor, start));
    parts.push(<mark key={`${source}-${index}`} className="rounded-sm bg-success/20 px-0.5 text-success" title={`매핑됨: ${source} → ${match.to || ''}`}>{source}</mark>);
    cursor = start + source.length;
  });
  if (!parts.length) return text;
  if (cursor < text.length) parts.push(text.slice(cursor));
  return parts;
}

export default function PersonalMappingHistory({apiBase, selectedId, onSelect, onRemove, disabled, revision, onStats}) {
  const [search, setSearch] = useState(''), [filter, setFilter] = useState('unresolved');
  const [page, setPage] = useState({notes:[], next_cursor:null});
  const [loading, setLoading] = useState(true), [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const request = useRef(null), loadingRef = useRef(false), scroll = useRef(null);
  const removing = useRef(false);
  const [deletingId, setDeletingId] = useState(null);
  const fetchPage = async (cursor, signal) => {
    const query = new URLSearchParams({search, unanswered:String(filter==='unanswered'),
      tests:String(filter==='tests'), all_records:String(['all','unresolved'].includes(filter)),
      unresolved:String(filter!=='all')});
    if (cursor) { query.set('before_at', cursor.at); query.set('before_id', cursor.id); }
    return localSpeechRequest(apiBase, `/mappings/history?${query}`, undefined, signal);
  };
  useEffect(() => {
    const controller = new AbortController();
    request.current = controller; loadingRef.current = true;
    setLoading(true); setError(''); setPage({notes:[], next_cursor:null});
    if (scroll.current) scroll.current.scrollTop = 0;
    const timer = setTimeout(() => {
      fetchPage(null, controller.signal).then(value => {
        if (!controller.signal.aborted) {setPage(value);onStats?.(value.stats);}
      }).catch(e => { if (!controller.signal.aborted) setError(e.message); }).finally(() => {
        if (!controller.signal.aborted) { loadingRef.current=false; setLoading(false); }
      });
    }, search ? 200 : 0);
    return () => { clearTimeout(timer); controller.abort(); request.current?.abort(); };
    // The search/filter snapshot belongs to this request; selection does not refetch it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apiBase, search, filter, refresh, revision, onStats]);
  const more = async () => {
    if (loadingRef.current || !page.next_cursor || error) return;
    loadingRef.current = true; setLoading(true);
    const controller = request.current;
    try {
      const next = await fetchPage(page.next_cursor, controller.signal);
      if (!controller.signal.aborted) {
        onStats?.(next.stats);
        setPage(old => next.stats?.revision!==old.stats?.revision ? next :
          {...next, notes:[...old.notes, ...next.notes.filter(note=>!old.notes.some(row=>row.id===note.id))]});
      }
    } catch (e) { if (!controller.signal.aborted) setError(e.message); }
    finally { if (!controller.signal.aborted) { loadingRef.current=false; setLoading(false); } }
  };
  const remove = async note => {
    if(disabled || removing.current) return;
    removing.current=true;setDeletingId(note.id);
    // An older page request must not put the deleted row or old counts back.
    request.current?.abort();
    const controller=new AbortController();request.current=controller;
    loadingRef.current=true;setLoading(false);
    try {
      const result=await onRemove(note);
      if(result && !controller.signal.aborted) {
        setPage(old=>({...old,notes:old.notes.filter(row=>row.id!==result.deleted_id),stats:result.stats}));
      }
    } finally {
      removing.current=false;
      if(!controller.signal.aborted) {loadingRef.current=false;setDeletingId(null);}
    }
  };
  return <div className="flex h-full min-h-0 flex-col gap-3">
    <Input disabled={!!deletingId} aria-label="매핑할 기록 검색" placeholder="인식 문장·당시 답변 검색" value={search} onChange={e=>setSearch(e.target.value)}/>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <ToggleGroup disabled={!!deletingId} className="flex-wrap justify-start" type="single" value={filter} onValueChange={value=>value && setFilter(value)} size="sm" variant="outline" aria-label="인식 기록 필터">
        <ToggleGroupItem value="unresolved">남은 오류</ToggleGroupItem><ToggleGroupItem value="normal">일반 질문</ToggleGroupItem><ToggleGroupItem value="unanswered">답변 없음</ToggleGroupItem><ToggleGroupItem value="tests">인식 테스트</ToggleGroupItem><ToggleGroupItem value="all">전체 기록</ToggleGroupItem>
      </ToggleGroup>
      <Button variant="ghost" size="sm" onClick={()=>setRefresh(old=>old+1)} disabled={loading || !!deletingId}>새로고침</Button>
    </div>
    <p className="text-sm text-muted-foreground"><span className="text-success">초록색은 등록한 매핑으로 보정된 단어입니다.</span> 문장 전체가 연결되면 목록에서 바로 빠집니다. 잘못 말했거나 고칠 필요가 없는 기록은 삭제하세요. 원본 기록과 등록한 매핑은 유지합니다.</p>
    <div ref={scroll} className="min-h-0 flex-1 overflow-y-auto overscroll-contain pr-2" role="region" aria-label="매핑할 인식 기록 목록"
      onScroll={e=>{const node=e.currentTarget; if(node.scrollHeight-node.scrollTop-node.clientHeight<100) more();}}>
      <ul className="flex flex-col gap-2">{page.notes.map(note=>{
        const detail=note.context?.local_question || {};
        return <li key={note.id} className="relative"><Button variant={selectedId===note.id?'secondary':'outline'} disabled={disabled}
          className="h-auto w-full justify-start whitespace-normal py-3 pl-3 pr-24 text-left" onClick={()=>onSelect(note)}
          aria-label={`${note.text} 기록 선택`} aria-pressed={selectedId===note.id}>
          <span className="flex min-w-0 flex-1 flex-col gap-2">
            <span className="flex flex-wrap items-center justify-between gap-2"><time className="text-xs text-muted-foreground">{new Date(note.created_at*1000).toLocaleString('ko-KR')}</time>
              <Badge variant="secondary">{detail.test?'인식 테스트':!note.reply?'답변 없음':detail.topic_name || '답변 있음'}</Badge></span>
            <span className="break-words font-medium">{mappedText(note.text, note.current_recognition)}</span>
            {detail.test ? <span className="break-words text-sm text-muted-foreground">당시 연결 {detail.is_command?'명령':'질문'}: {detail.topic_name || '선택하지 못함'} · 답변 생성·명령 전송 안 함</span>
              : <span className="break-words text-sm text-muted-foreground">당시 답변: {note.reply || '없음'}</span>}
            {note.current_recognition && <span className="break-words text-sm text-muted-foreground">현재 연결: {note.current_recognition.topic_name || '선택하지 못함'}</span>}
            {note.current_recognition?.mapping_preview_text && note.current_recognition.mapping_preview_text !== note.text &&
              <span className="break-words text-sm text-muted-foreground">보정 미리보기: {note.current_recognition.mapping_preview_text}</span>}
            {!note.current_recognition?.resolved && !!note.current_recognition?.mapping_matches?.length &&
              <span className="text-sm text-muted-foreground">단어는 보정됐지만 문장 전체는 아직 연결되지 않았습니다.</span>}
          </span>
        </Button><Button type="button" variant="outline" size="sm" className="absolute right-3 top-1/2 -translate-y-1/2"
          disabled={disabled || !!deletingId} onClick={()=>remove(note)} aria-label={`${note.text} 기록 삭제`}
          title="매핑 검토 목록에서 이 기록 삭제"><Trash2 data-icon="inline-start"/>{deletingId===note.id?'삭제 중…':'삭제'}</Button></li>;
      })}</ul>
      {loading && <p role="status" className="py-3 text-sm text-muted-foreground">기록을 불러오는 중입니다.</p>}
      {error && <Alert variant="destructive"><AlertDescription>{error}<Button variant="outline" size="sm" onClick={()=>setRefresh(old=>old+1)}>기록 다시 불러오기</Button></AlertDescription></Alert>}
      {!loading && !error && !page.notes.length && <Empty><EmptyHeader><EmptyTitle>해당하는 기록이 없습니다</EmptyTitle><EmptyDescription>검색어나 기록 필터를 바꿔 보세요.</EmptyDescription></EmptyHeader></Empty>}
      {!loading && page.next_cursor && <Button variant="outline" className="my-3 w-full" disabled={!!deletingId} onClick={more}>이전 기록 더 보기</Button>}
    </div>
  </div>;
}
