import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import IracingManual from '../components/IracingManual';
import LmuManual from '../components/LmuManual';
import { safetyAudioClass, safetyAudioRank } from '../lib/safetyAudio';
const evidence=[];
test.each([['iracing',IracingManual],['lmu',LmuManual]])('current %s manual must not promise immunity from safety interruptions',(game,Manual)=>{
 const view=render(<Manual hasAnalysis={false}/>);
 fireEvent.change(screen.getByRole('searchbox',{name:'사용 가이드 검색'}),{target:{value:'중간에 끊기지'}});
 const absolutes=screen.queryAllByText(/중간에 끊기지 않습니다|어떤 음성도 끊지 못합니다/).map(x=>x.textContent);
 evidence.push({game,level:'MOUNTED_COMPONENT_SYNTHETIC_CONTROL',absolute_promises:absolutes,
  red_safety_class:safetyAudioClass({key:'red',priority:2}),red_rank:safetyAudioRank('red'),
  required:'Fresh valid safety warnings can interrupt answers; ordinary priority2 remains protected.'});
 expect(absolutes).toEqual([]);
 fireEvent.change(screen.getByRole('searchbox',{name:'사용 가이드 검색'}),{target:{value:''}});
 expect(view.container.textContent).toMatch(/일반 보고/);
 expect(view.container.textContent).toMatch(/좌우 차량·적기·FCY·전방 위험/);
 expect(view.container.textContent).toMatch(/같은 게임·주행·질문/);
 expect(view.container.textContent).toMatch(/제한 시간과 재개 조건/);
 expect(safetyAudioClass({key:'fuel',priority:2})).toBeUndefined();
 view.unmount();
});
