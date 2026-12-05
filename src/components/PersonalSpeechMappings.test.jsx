import React from 'react';
import {render,screen,fireEvent,waitFor,within,act} from '@testing-library/react';
import LocalSpeechHistory from './LocalSpeechHistory';

const note={id:'one',created_at:1,text:'사랑 거리.',reply:'앞차와 2초 차.',context:{game:'lmu',local_question:{result:'text_only',total_ms:50}}};
const other={...note,id:'two',text:'궈차랑 거리.',reply:''};
const row={id:'mapping-one',source:'사랑',replacement:'뒷차랑',game:'both',example:note.text,example_game:'lmu'};
const response=data=>Promise.resolve({ok:true,json:async()=>data});
const preview=body=>({topic_name:'뒤차 간격',normalized_text:'뒤차랑 거리.',revision:0,personal_mapping:{status:'applied',ids:[body.mapping_id || 'draft']}});
function setupFetch(override){
  global.fetch=jest.fn((url,options)=>{
    const custom=override?.(url,options); if(custom) return custom;
    if(url.includes('/history?'))return response({notes:[note,other],next_cursor:null});
    if(url.endsWith('/preview'))return response(preview(JSON.parse(options.body)));
    return response({revision:0,mappings:[]});
  });
}
afterEach(()=>{delete global.fetch;});
async function open(){
  render(<LocalSpeechHistory notes={[note]} apiBase="http://localhost:9998"/>);
  expect(global.fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button',{name:'사랑 거리. 단어 매핑'}));
  await waitFor(()=>expect(screen.getByLabelText('선택한 단어')).toBeEnabled());
  await screen.findByRole('button',{name:'사랑 거리. 기록 선택'});
}

test('selects separate words, focuses replacement, auto-previews and persists only the chosen word; edit/delete remain available',async()=>{
 let revision=0,rows=[];
 setupFetch((url,options)=>{
   if(url.endsWith('/preview'))return response({...preview(JSON.parse(options.body)),revision});
   if(url.endsWith('/delete')){revision++;rows=[];return response({revision,mappings:rows});}
   if(url.endsWith('/mappings')){
     if(options?.method==='POST'){revision++;rows=[{...JSON.parse(options.body),id:row.id}];}
     return response({revision,mappings:rows});
   }
 });
 await open();
 const form=within(screen.getByRole('form',{name:'단어 매핑 편집'}));
 expect(form.getByLabelText('선택한 단어')).toHaveValue('');
 fireEvent.click(screen.getByRole('radio',{name:'사랑 선택'}));
 expect(form.getByLabelText('선택한 단어')).toHaveValue('사랑');
 expect(form.getByLabelText('바꿀 단어')).toHaveFocus();
 fireEvent.click(screen.getByRole('radio',{name:'거리 선택'}));
 expect(form.getByLabelText('선택한 단어')).toHaveValue('거리');
 fireEvent.click(screen.getByRole('radio',{name:'사랑 선택'}));
 fireEvent.change(form.getByLabelText('바꿀 단어'),{target:{value:row.replacement}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'저장하고 적용'})).toBeEnabled());
 expect(screen.getByText('연결 질문: 뒤차 간격')).toBeInTheDocument();
 fireEvent.click(screen.getByRole('button',{name:'저장하고 적용'}));
 await screen.findByText(/저장했습니다/);
 const saved=global.fetch.mock.calls.find(([url,options])=>url.endsWith('/mappings')&&options?.method==='POST');
 expect(saved[0]).toBe('http://localhost:9998/api/live-coach/local-speech/mappings');
 expect(JSON.parse(saved[1].body)).toEqual({...row,id:undefined,mapping_id:null,revision:0});
 expect(screen.getByText('인식: 사랑 거리.')).toBeInTheDocument();
 fireEvent.mouseDown(screen.getByRole('tab',{name:'저장한 매핑 (1)'}),{button:0,ctrlKey:false});
 fireEvent.click(await screen.findByRole('button',{name:'사랑 매핑 수정'}));
 expect(form.getByLabelText('바꿀 단어')).toHaveValue('뒷차랑');
 fireEvent.change(form.getByLabelText('바꿀 단어'),{target:{value:'뒤차랑'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'수정하고 적용'})).toBeEnabled());
 fireEvent.click(screen.getByRole('button',{name:'수정하고 적용'}));
 await screen.findByText('사랑 → 뒤차랑');
 fireEvent.click(screen.getByRole('button',{name:'사랑 매핑 삭제'}));
 await screen.findByText('등록한 개인 매핑이 없습니다');
 expect(screen.getByText(/등록 개수 제한 없음/)).toBeInTheDocument();
});

test('switching records cancels an old preview and cannot save the previous word on the new sentence',async()=>{
 let resolveOld;
 setupFetch((url)=>url.endsWith('/preview')?new Promise(resolve=>{resolveOld=resolve;}):null);
 await open();
 fireEvent.click(screen.getByRole('radio',{name:'사랑 선택'}));
 fireEvent.change(screen.getByLabelText('바꿀 단어'),{target:{value:'뒷차랑'}});
 await waitFor(()=>expect(resolveOld).toBeDefined());
 fireEvent.click(screen.getByRole('button',{name:'궈차랑 거리. 기록 선택'}));
 await act(async()=>{resolveOld({ok:true,json:async()=>preview({})});});
 expect(screen.getByLabelText('선택한 단어')).toHaveValue('');
 expect(screen.getByLabelText('바꿀 단어')).toHaveValue('');
 expect(screen.getByRole('button',{name:'저장하고 적용'})).toBeDisabled();
 expect(screen.queryByText('연결 질문: 뒤차 간격')).not.toBeInTheDocument();
 fireEvent.click(screen.getByRole('radio',{name:'궈차랑 선택'}));
 expect(screen.getByLabelText('선택한 단어')).toHaveValue('궈차랑');
});

test('searches server history, follows cursors and retains unsaved input after save failure',async()=>{
 setupFetch((url,options)=>{
   if(url.includes('/history?')){
     const query=new URL(url).searchParams;
     if(query.get('search'))return response({notes:[other],next_cursor:null});
     return response(query.has('before_id')?{notes:[other],next_cursor:null}:{notes:[note],next_cursor:{at:1,id:'one'}});
   }
   if(url.endsWith('/mappings')&&options?.method==='POST')return Promise.resolve({ok:false,json:async()=>({detail:'저장 권한을 확인하세요.'})});
 });
 await open();
 fireEvent.click(screen.getByRole('button',{name:'이전 기록 더 보기'}));
 await screen.findByRole('button',{name:'궈차랑 거리. 기록 선택'});
 expect(global.fetch.mock.calls.some(([url])=>url.includes('before_id=one'))).toBe(true);
 fireEvent.click(screen.getByRole('radio',{name:'사랑 선택'}));
 fireEvent.change(screen.getByLabelText('바꿀 단어'),{target:{value:'뒷차랑'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'저장하고 적용'})).toBeEnabled());
 fireEvent.click(screen.getByRole('button',{name:'저장하고 적용'}));
 await screen.findByText('저장 권한을 확인하세요.');
 expect(screen.getByLabelText('바꿀 단어')).toHaveValue('뒷차랑');
 fireEvent.change(screen.getByLabelText('매핑할 기록 검색'),{target:{value:'궈차랑'}});
 await waitFor(()=>expect(screen.queryByRole('button',{name:'사랑 거리. 기록 선택'})).not.toBeInTheDocument());
 await screen.findByRole('button',{name:'궈차랑 거리. 기록 선택'});
 expect(screen.getByLabelText('바꿀 단어')).toHaveValue('뒷차랑');
});

test('save removes all resolved records, updates whole-history counts, and delete brings them back',async()=>{
 let revision=0,rows=[];
 setupFetch((url,options)=>{
   if(url.includes('/history?'))return response({notes:rows.length?[]:[note,other],next_cursor:null,
     stats:{revision,unresolved:rows.length?0:2,resolved_by_mapping:rows.length?2:0}});
   if(url.endsWith('/preview'))return response({...preview(JSON.parse(options.body)),revision});
   if(url.endsWith('/delete')){revision++;rows=[];return response({revision,mappings:rows});}
   if(url.endsWith('/mappings')){
     if(options?.method==='POST'){revision++;rows=[{...JSON.parse(options.body),id:row.id}];}
     return response({revision,mappings:rows});
   }
 });
 await open();
 expect(await screen.findByText('남은 인식 오류 2건')).toBeInTheDocument();
 fireEvent.click(screen.getByRole('radio',{name:'사랑 선택'}));
 fireEvent.change(screen.getByLabelText('바꿀 단어'),{target:{value:'뒷차랑'}});
 await waitFor(()=>expect(screen.getByRole('button',{name:'저장하고 적용'})).toBeEnabled());
 fireEvent.click(screen.getByRole('button',{name:'저장하고 적용'}));
 await screen.findByText('남은 인식 오류 0건');
 expect(screen.getByText('등록한 매핑 1개')).toBeInTheDocument();
 expect(screen.getByText('매핑으로 해결 2건')).toBeInTheDocument();
 expect(screen.queryByRole('button',{name:'사랑 거리. 기록 선택'})).not.toBeInTheDocument();
 expect(screen.queryByRole('button',{name:'궈차랑 거리. 기록 선택'})).not.toBeInTheDocument();
 fireEvent.mouseDown(screen.getByRole('tab',{name:'저장한 매핑 (1)'}),{button:0,ctrlKey:false});
 fireEvent.click(await screen.findByRole('button',{name:'사랑 매핑 삭제'}));
 await screen.findByText('남은 인식 오류 2건');
 fireEvent.mouseDown(screen.getByRole('tab',{name:'인식 기록'}),{button:0,ctrlKey:false});
 await screen.findByRole('button',{name:'사랑 거리. 기록 선택'});
});

test('test filter shows its linked command instead of an unanswered reply and excludes it from unanswered requests',async()=>{
 setupFetch((url)=>{
   if(!url.includes('/history?'))return null;
   const query=new URL(url).searchParams;
   return response({notes:query.get('tests')==='true'?[{...other,context:{game:'iracing',local_question:{test:true,is_command:true,topic_name:'타이어 교체 취소'}}}]:[note],next_cursor:null});
 });
 await open();
 fireEvent.click(screen.getByRole('radio',{name:'인식 테스트',exact:true}));
 expect(await screen.findByText('당시 연결 명령: 타이어 교체 취소 · 답변 생성·명령 전송 안 함')).toBeInTheDocument();
 expect(within(screen.getByRole('region',{name:'매핑할 인식 기록 목록'})).queryByText('당시 답변: 없음')).not.toBeInTheDocument();
 fireEvent.click(screen.getByRole('radio',{name:'답변 없음',exact:true}));
 await waitFor(()=>expect(global.fetch.mock.calls.some(([url])=>url.includes('unanswered=true&tests=false'))).toBe(true));
});

test('marks only corrected words green while a different word keeps the sentence unresolved',async()=>{
 const partial = {...other,text:'피트 타이이어 교체취.',current_recognition:{resolved:false,
   mapping_matches:[{from:'교체취',to:'교체 취소',mapping_id:'cancel'}],
   mapping_preview_text:'피트 타이이어 교체 취소.'}};
 setupFetch(url=>url.includes('/history?')?response({notes:[note,partial],next_cursor:null}):null);
 await open();
 const card=within(await screen.findByRole('button',{name:'피트 타이이어 교체취. 기록 선택',exact:true}));
 const corrected=card.getByText('교체취',{exact:true});
 expect(corrected.tagName).toBe('MARK');
 expect(corrected).toHaveClass('text-success');
 expect(corrected).toHaveAttribute('title','매핑됨: 교체취 → 교체 취소');
 expect(card.getByText('보정 미리보기: 피트 타이이어 교체 취소.')).toBeInTheDocument();
 expect(card.getByText('단어는 보정됐지만 문장 전체는 아직 연결되지 않았습니다.')).toBeInTheDocument();
 expect(corrected.parentElement.textContent).toBe('피트 타이이어 교체취.');
 expect(corrected.parentElement.querySelectorAll('mark')).toHaveLength(1);
});

test('record delete removes only that card, refreshes counts, clears the selected editor and keeps saved mappings',async()=>{
 let records=[note,other];
 setupFetch((url)=>{
   if(url.endsWith('/history/one/delete')){records=[other];return response({deleted_id:'one',stats:{revision:0,unresolved:1,resolved_by_mapping:0}});}
   if(url.includes('/history?'))return response({notes:records,next_cursor:null,stats:{revision:0,unresolved:records.length,resolved_by_mapping:0}});
   if(url.endsWith('/mappings'))return response({revision:0,mappings:[row]});
 });
 await open();
 await screen.findByText('남은 인식 오류 2건');
 fireEvent.click(screen.getByRole('radio',{name:'사랑 선택'}));
 const button=screen.getByRole('button',{name:'사랑 거리. 기록 삭제'});
 expect(button.parentElement.closest('button')).toBeNull();
 fireEvent.click(button);
 await screen.findByText('남은 인식 오류 1건');
 expect(screen.queryByRole('button',{name:'사랑 거리. 기록 선택'})).not.toBeInTheDocument();
 expect(screen.getByRole('button',{name:'궈차랑 거리. 기록 선택'})).toBeInTheDocument();
 expect(screen.getByText('고칠 기록을 선택하세요')).toBeInTheDocument();
 expect(screen.getByText('등록한 매핑 1개')).toBeInTheDocument();
 expect(screen.getByText('인식: 사랑 거리.')).toBeInTheDocument(); // Original history is separate.
 fireEvent.click(screen.getByRole('button',{name:'새로고침',exact:true}));
 await waitFor(()=>expect(screen.queryByRole('button',{name:'사랑 거리. 기록 선택'})).not.toBeInTheDocument());
 expect(global.fetch.mock.calls.filter(([url,options])=>options?.method==='POST'&&!url.endsWith('/preview'))
   .map(([url])=>url)).toEqual(['http://localhost:9998/api/live-coach/local-speech/mappings/history/one/delete']);
});

test('failed record deletion keeps the row, counts, and unsaved edit; deleting another record keeps selection',async()=>{
 let fails=true;
 setupFetch((url)=>{
   if(url.endsWith('/history/two/delete'))return fails?Promise.resolve({ok:false,json:async()=>({detail:'삭제를 저장하지 못했습니다.'})})
     :response({deleted_id:'two',stats:{revision:0,unresolved:1,resolved_by_mapping:0}});
   if(url.includes('/history?'))return response({notes:[note,other],next_cursor:null,stats:{revision:0,unresolved:2,resolved_by_mapping:0}});
 });
 await open();
 fireEvent.click(screen.getByRole('radio',{name:'사랑 선택'}));
 fireEvent.change(screen.getByLabelText('바꿀 단어'),{target:{value:'뒷차랑'}});
 fireEvent.click(screen.getByRole('button',{name:'궈차랑 거리. 기록 삭제'}));
 await screen.findByText('삭제를 저장하지 못했습니다.');
 expect(screen.getByText('남은 인식 오류 2건')).toBeInTheDocument();
 expect(screen.getByRole('button',{name:'궈차랑 거리. 기록 선택'})).toBeInTheDocument();
 expect(screen.getByLabelText('바꿀 단어')).toHaveValue('뒷차랑');
 fails=false;fireEvent.click(screen.getByRole('button',{name:'궈차랑 거리. 기록 삭제'}));
 await screen.findByText('남은 인식 오류 1건');
 expect(screen.getByLabelText('바꿀 단어')).toHaveValue('뒷차랑');
 expect(screen.getByRole('button',{name:'사랑 거리. 기록 선택'})).toHaveAttribute('aria-pressed','true');
});

test('a delayed older page cannot restore a deleted record or its old error count',async()=>{
 let finishPage;
 setupFetch((url)=>{
   if(url.endsWith('/history/one/delete'))return response({deleted_id:'one',stats:{revision:0,unresolved:1,resolved_by_mapping:0}});
   if(url.includes('/history?')){
     if(url.includes('before_id='))return new Promise(resolve=>{finishPage=resolve;});
     return response({notes:[note],next_cursor:{at:1,id:'one'},stats:{revision:0,unresolved:2,resolved_by_mapping:0}});
   }
 });
 await open();
 fireEvent.click(screen.getByRole('button',{name:'이전 기록 더 보기'}));
 await waitFor(()=>expect(finishPage).toBeDefined());
 fireEvent.click(screen.getByRole('button',{name:'사랑 거리. 기록 삭제'}));
 await screen.findByText('남은 인식 오류 1건');
 await act(async()=>{finishPage({ok:true,json:async()=>({notes:[note,other],next_cursor:null,stats:{revision:0,unresolved:2,resolved_by_mapping:0}})});});
 expect(screen.queryByRole('button',{name:'사랑 거리. 기록 선택'})).not.toBeInTheDocument();
 expect(screen.getByText('남은 인식 오류 1건')).toBeInTheDocument();
 expect(screen.getByRole('button',{name:'이전 기록 더 보기'})).toBeEnabled();
});
