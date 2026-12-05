import React, {useEffect, useMemo, useRef, useState} from 'react';
import {localSpeechRequest} from '../useLocalSpeech';
import PersonalMappingHistory from './PersonalMappingHistory';
import {Button} from './ui/button';
import {Input} from './ui/input';
import {Field, FieldDescription, FieldGroup, FieldLabel} from './ui/field';
import {Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle} from './ui/dialog';
import {NativeSelect, NativeSelectOption} from './ui/native-select';
import {Alert, AlertDescription} from './ui/alert';
import {Empty, EmptyDescription, EmptyHeader, EmptyTitle} from './ui/empty';
import {Badge} from './ui/badge';
import {Tabs, TabsContent, TabsList, TabsTrigger} from './ui/tabs';
import {ToggleGroup, ToggleGroupItem} from './ui/toggle-group';
import {Separator} from './ui/separator';

const GAME_NAMES = {both:'두 게임 공통', iracing:'iRacing', lmu:'LMU'};
const emptyForm = game => ({source:'', replacement:'', example:'', game:'both', example_game:game==='lmu'?'lmu':'iracing', mapping_id:null});
const keyOf = value => value.normalize('NFKC').replace(/[\s.,!?·]/g,'').toLowerCase();

export default function PersonalSpeechMappings({apiBase='', seed, game='iracing', onClose}) {
  const [snapshot, setSnapshot] = useState(null);
  const [stats, setStats] = useState(null);
  const [selected, setSelected] = useState(seed || null);
  const [form, setForm] = useState(()=>({...emptyForm(seed?.context?.game || game),example:seed?.text || ''}));
  const [tab, setTab] = useState('history'), [search, setSearch] = useState('');
  const [visible, setVisible] = useState(50), [selectedWord, setSelectedWord] = useState('');
  const [optionsOpen, setOptionsOpen] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [preview, setPreview] = useState(null), [previewError, setPreviewError] = useState('');
  const [checking, setChecking] = useState(false), [retry, setRetry] = useState(0);
  const replacementInput = useRef(null);
  const ready = !!snapshot && !busy;
  const formKey = JSON.stringify(form);
  const revision = snapshot?.revision;
  useEffect(() => {
    const controller = new AbortController();
    localSpeechRequest(apiBase, '/mappings', undefined, controller.signal).then(value=>{
      if (!controller.signal.aborted) setSnapshot(value);
    }).catch(e => {if (!controller.signal.aborted) setError(e.message);});
    return () => controller.abort();
  }, [apiBase]);
  useEffect(() => {
    const controller = new AbortController();
    const values = JSON.parse(formKey);
    setPreview(null); setPreviewError('');
    if (revision===undefined || !values.source.trim() || !values.replacement.trim() || !values.example.trim()) {
      setChecking(false); return () => controller.abort();
    }
    setChecking(true);
    const timer = setTimeout(() => {
      localSpeechRequest(apiBase, '/mappings/preview', values, controller.signal).then(result => {
        if (!controller.signal.aborted) setPreview({key:formKey,result});
      }).catch(e => {if (!controller.signal.aborted) setPreviewError(e.message);}).finally(()=>{
        if (!controller.signal.aborted) setChecking(false);
      });
    }, 300);
    return () => {clearTimeout(timer);controller.abort();};
  }, [apiBase, formKey, revision, retry]);
  const result = preview?.key===formKey ? preview.result : null;
  const applied = result?.personal_mapping?.status==='applied' && result.personal_mapping.ids.includes(form.mapping_id || 'draft');
  const canSave = ready && applied && result.revision===revision && !checking;
  const words = useMemo(()=>Array.from(form.example.matchAll(/[가-힣a-zA-Z0-9]+/g),match=>match[0]),[form.example]);
  const savedRows = useMemo(()=> (snapshot?.mappings || []).filter(row=>[row.source,row.replacement].join(' ').includes(search)),[snapshot,search]);
  const action = async task => {
    setBusy(true); setError(''); setNotice('');
    try {return await task();} catch(e) {setError(e.message);return null;} finally {setBusy(false);}
  };
  const change = (key,value) => {
    setForm(old=>({...old,[key]:value,...(key==='game' && value!=='both'?{example_game:value}:{})}));
    if (key==='source' || key==='example') setSelectedWord('');
    setPreview(null); setError(''); setNotice('');
  };
  const selectNote = note => {
    setSelected(note); setForm({...emptyForm(note.context?.game || game),example:note.text});
    setSelectedWord(''); setPreview(null); setError(''); setNotice('');
    setOptionsOpen(false);
  };
  const selectWord = value => {
    if (!value) return;
    const source = value==='whole'?form.example:words[Number(value)];
    const existing = snapshot?.mappings.find(row=>keyOf(row.source)===keyOf(source) && row.game===form.game);
    setSelectedWord(value); setPreview(null); setError(''); setNotice('');
    setForm(old=>({...old,source,replacement:existing?.replacement || '',mapping_id:existing?.id || null}));
    replacementInput.current?.focus();
  };
  const edit = row => {
    setForm({source:row.source,replacement:row.replacement,game:row.game,example:row.example,example_game:row.example_game,mapping_id:row.id});
    setSelected(null); setSelectedWord(''); setPreview(null); setError(''); setNotice('');
    setOptionsOpen(false);
  };
  const save = event => {
    event.preventDefault(); if (!canSave) return;
    action(async()=>{
      const next=await localSpeechRequest(apiBase,'/mappings',{...form,revision});
      const saved=next.mappings.find(row=>keyOf(row.source)===keyOf(form.source) && row.game===form.game);
      setSnapshot(next); setForm(old=>({...old,mapping_id:saved.id}));
      setNotice(`저장했습니다. “${form.source}” → “${form.replacement}” · 다음 질문부터 바로 적용됩니다.`);
    });
  };
  const remove = row => action(async()=>{
    const next=await localSpeechRequest(apiBase,`/mappings/${encodeURIComponent(row.id)}/delete`,{revision});
    setSnapshot(next);
    if(form.mapping_id===row.id) setForm(old=>({...old,mapping_id:null,replacement:''}));
    setNotice(`“${row.source}” 매핑을 삭제했습니다.`);
  });
  const removeHistory = note => action(async()=>{
    const removed=await localSpeechRequest(apiBase,`/mappings/history/${encodeURIComponent(note.id)}/delete`,{});
    setStats(removed.stats);
    if(selected?.id===note.id) {
      setSelected(null);setForm(emptyForm(game));setSelectedWord('');setPreview(null);setOptionsOpen(false);
    }
    setNotice('선택한 기록을 매핑 검토 목록에서 삭제했습니다.');
    return removed;
  });
  const refresh = () => action(async()=>{setSnapshot(await localSpeechRequest(apiBase,'/mappings'));setPreview(null);});
  const showForm = form.example || form.mapping_id || tab==='saved';
  return <Dialog open onOpenChange={open=>{if(!open && !busy) onClose();}}>
    <DialogContent className="flex h-[92vh] w-[calc(100vw-2rem)] max-w-6xl flex-col gap-0 overflow-hidden p-0">
      <DialogHeader className="shrink-0 px-6 py-5 pr-12"><DialogTitle>단어 매핑</DialogTitle>
        <DialogDescription>왼쪽에서 기록을 고르고, 오른쪽에서 틀린 단어를 눌러 바꿔 주세요. 저장하면 다음 질문부터 적용됩니다.</DialogDescription>
        <div className="flex flex-wrap gap-2" role="status" aria-label="매핑 처리 현황">
          <Badge variant="outline">남은 인식 오류 {stats && stats.revision===revision?`${stats.unresolved}건`:'확인 중'}</Badge>
          <Badge variant="secondary">등록한 매핑 {snapshot?`${snapshot.mappings.length}개`:'확인 중'}</Badge>
          {stats && stats.revision===revision && <Badge variant="outline">매핑으로 해결 {stats.resolved_by_mapping}건</Badge>}
        </div>
        <p className="text-xs text-muted-foreground">오류 수는 검토 목록에서 현재 질문·명령 연결이 미확인인 건수입니다. 삭제한 기록은 제외하고 같은 문장의 반복 기록은 각각 셉니다.</p>
      </DialogHeader>
      <Separator/>
      <div className="grid min-h-0 flex-1 grid-rows-[minmax(180px,0.7fr)_minmax(0,1fr)] md:grid-cols-[minmax(280px,0.9fr)_minmax(0,1.1fr)] md:grid-rows-1">
        <Tabs value={tab} onValueChange={setTab} className="flex min-h-0 min-w-0 flex-col border-b p-4 md:border-b-0 md:border-r">
          <TabsList className="w-full shrink-0"><TabsTrigger value="history" className="flex-1">인식 기록</TabsTrigger><TabsTrigger value="saved" className="flex-1">저장한 매핑{snapshot?` (${snapshot.mappings.length})`:''}</TabsTrigger></TabsList>
          <TabsContent value="history" forceMount hidden={tab!=='history'} className="min-h-0 flex-1 data-[state=inactive]:hidden">
            <PersonalMappingHistory apiBase={apiBase} selectedId={selected?.id} onSelect={selectNote} onRemove={removeHistory} disabled={busy} revision={revision} onStats={setStats}/>
          </TabsContent>
          <TabsContent value="saved" className="min-h-0 flex-1 overflow-y-auto">
            <div className="flex flex-col gap-3">
              <Input aria-label="저장한 매핑 검색" placeholder="인식된 단어·바꿀 단어 검색" value={search} onChange={e=>{setSearch(e.target.value);setVisible(50);}}/>
              <div className="flex flex-wrap gap-2"><Button variant="outline" size="sm" disabled={busy} onClick={refresh}>목록 새로고침</Button><Button variant="outline" size="sm" disabled={!ready} onClick={()=>{setSelected(null);setForm(emptyForm(game));setPreview(null);setSelectedWord('');setNotice('');setError('');setOptionsOpen(true);}}>직접 추가</Button></div>
              {savedRows.length ? <ul className="flex flex-col gap-2">{savedRows.slice(0,visible).map(row=><li key={row.id} className="flex items-center gap-2">
                <Button variant={form.mapping_id===row.id?'secondary':'outline'} className="h-auto min-w-0 flex-1 justify-start whitespace-normal py-3 text-left" disabled={busy} onClick={()=>edit(row)} aria-label={`${row.source} 매핑 수정`}>
                  <span className="flex min-w-0 flex-col gap-2"><span className="break-words">{row.source} → {row.replacement}</span><Badge variant="secondary">{GAME_NAMES[row.game]}</Badge></span>
                </Button><Button variant="ghost" size="sm" disabled={busy} onClick={()=>remove(row)} aria-label={`${row.source} 매핑 삭제`}>삭제</Button>
              </li>)}</ul>:<Empty><EmptyHeader><EmptyTitle>{search?'검색 결과가 없습니다':'등록한 개인 매핑이 없습니다'}</EmptyTitle><EmptyDescription>인식 기록에서 틀린 단어를 선택해 등록하세요.</EmptyDescription></EmptyHeader></Empty>}
              {savedRows.length>visible && <Button variant="outline" onClick={()=>setVisible(old=>old+50)}>매핑 더 보기</Button>}
            </div>
          </TabsContent>
        </Tabs>
        <form onSubmit={save} className="flex min-h-0 min-w-0 flex-col" aria-label="단어 매핑 편집">
          <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto overscroll-contain p-5">
            {error && <Alert variant="destructive"><AlertDescription>{error}{!snapshot && <Button type="button" variant="outline" size="sm" onClick={refresh}>다시 불러오기</Button>}</AlertDescription></Alert>}
            {notice && <p role="status" className="text-sm">{notice}</p>}
            {!snapshot && !error && <p role="status">매핑을 불러오는 중입니다.</p>}
            {!showForm ? <Empty><EmptyHeader><EmptyTitle>고칠 기록을 선택하세요</EmptyTitle><EmptyDescription>왼쪽 목록에서 잘못 인식했거나 답변이 맞지 않았던 문장을 선택합니다.</EmptyDescription></EmptyHeader></Empty>:<>
              <div className="flex flex-col gap-3"><h3 className="font-semibold">1. 틀린 단어 선택</h3>
                <p className="break-words text-sm text-muted-foreground">인식 문장: {form.example || '확인할 문장을 입력하세요.'}</p>
                <ToggleGroup type="single" variant="outline" className="flex-wrap justify-start gap-2" aria-label="고칠 단어 선택" value={selectedWord} onValueChange={selectWord} disabled={!ready}>
                  {words.map((word,index)=><ToggleGroupItem key={index} value={String(index)} aria-label={`${word} 선택`}>{word}</ToggleGroupItem>)}
                </ToggleGroup>
                {words.length>1 && <Button type="button" variant="ghost" size="sm" className="self-start" disabled={!ready} onClick={()=>selectWord('whole')}>문장 전체 선택</Button>}
                {selected && <p className="break-words text-sm text-muted-foreground">{selected.context?.local_question?.test
                  ? `인식 테스트 · 당시 연결: ${selected.context.local_question.topic_name || '선택하지 못함'} · 답변 생성·명령 전송 안 함`
                  : `당시 답변: ${selected.reply || '없음'}`}</p>}
              </div>
              <Separator/>
              <h3 className="font-semibold">2. 바꿀 단어 입력</h3>
              <FieldGroup className="gap-4">
                <Field data-disabled={!ready}><FieldLabel htmlFor="speech-mapping-source">선택한 단어</FieldLabel>
                  <Input id="speech-mapping-source" value={form.source} onChange={e=>change('source',e.target.value)} placeholder="위에서 틀린 단어를 누르세요" maxLength={200} disabled={!ready} required/>
                  <FieldDescription>붙어 있는 단어는 여기서 고칠 부분만 남길 수 있습니다.</FieldDescription>
                </Field>
                <Field data-disabled={!ready} data-invalid={!!previewError}><FieldLabel htmlFor="speech-mapping-replacement">바꿀 단어</FieldLabel>
                  <Input ref={replacementInput} id="speech-mapping-replacement" value={form.replacement} onChange={e=>change('replacement',e.target.value)} placeholder="예: 뒷차랑" maxLength={200} disabled={!ready} required aria-invalid={!!previewError}/>
                </Field>
                <Field data-disabled={!ready}><FieldLabel htmlFor="speech-mapping-game">적용할 게임</FieldLabel>
                  <NativeSelect id="speech-mapping-game" value={form.game} onChange={e=>change('game',e.target.value)} disabled={!ready}>
                    {Object.entries(GAME_NAMES).map(([value,label])=><NativeSelectOption key={value} value={value}>{label}</NativeSelectOption>)}
                  </NativeSelect>
                </Field>
              </FieldGroup>
              <details open={optionsOpen} onToggle={e=>setOptionsOpen(e.currentTarget.open)}><summary className="cursor-pointer text-sm text-muted-foreground">확인할 문장·게임 변경</summary><FieldGroup className="mt-3 gap-3">
                <Field><FieldLabel htmlFor="speech-mapping-example">확인할 인식 문장</FieldLabel><Input id="speech-mapping-example" value={form.example} onChange={e=>change('example',e.target.value)} maxLength={500} disabled={!ready} required/></Field>
                {form.game==='both' && <Field><FieldLabel htmlFor="speech-mapping-example-game">질문을 확인할 게임</FieldLabel><NativeSelect id="speech-mapping-example-game" value={form.example_game} onChange={e=>change('example_game',e.target.value)} disabled={!ready}><NativeSelectOption value="iracing">iRacing</NativeSelectOption><NativeSelectOption value="lmu">LMU</NativeSelectOption></NativeSelect></Field>}
              </FieldGroup></details>
            </>}
          </div>
          <Separator/>
          <div className="flex shrink-0 flex-col gap-3 p-4">
            <div aria-live="polite" className="text-sm">
              {checking ? <p>보정 결과를 확인하고 있습니다…</p>:previewError ? <p className="text-destructive">{previewError} <Button type="button" variant="ghost" size="sm" onClick={()=>setRetry(old=>old+1)}>다시 확인</Button></p>:result ? <>
                <p className="break-words">보정 후: {result.normalized_text || form.example}</p><p>연결 {result.command?'명령':'질문'}: {result.topic_name || '선택하지 못함'}</p>
                {result.command && <p className="text-muted-foreground">미리보기에서는 명령을 전송하지 않습니다. 다음 발화부터 기존 피트 명령 설정에 따라 적용됩니다.</p>}
                {!applied && <p className="text-muted-foreground">{result.personal_mapping_note || '단어와 전체 질문을 확인해 주세요.'}</p>}
                {result.revision!==revision && <p>매핑 목록이 변경됐습니다. <Button type="button" variant="outline" size="sm" disabled={busy} onClick={refresh}>목록 새로고침</Button></p>}
              </>:<p className="text-muted-foreground">단어를 고르고 바꿀 말을 입력하면 보정 결과가 표시됩니다.</p>}
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3"><p className="text-xs text-muted-foreground">이 PC에 저장 · 등록 개수 제한 없음<br/>로그 보내기 동의 후 다음 주행 종료 뒤 매핑 로그 전송<br/>기존 기록 보존 · 직접 등록한 피트 표현도 보정</p><Button type="submit" disabled={!canSave}>{busy?'저장 중…':form.mapping_id?'수정하고 적용':'저장하고 적용'}</Button></div>
          </div>
        </form>
      </div>
    </DialogContent>
  </Dialog>;
}
