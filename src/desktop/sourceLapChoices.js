// Keep fragments visible while giving a numeric lap choice one actual segment.
export function sourceLapChoices(laps=[]) {
  const preferred=new Map(),counts=new Map();
  const rank=(lap,index)=>[
    Number(lap.status==='VALID'),Number(lap.measurement_eligible===true),
    Number((lap.selection_roles || []).some(role=>role==='TARGET'||role==='REFERENCE')),
    Number(lap.complete===true || ['VALID','INVALID'].includes(lap.status)),
    lap.sample_range ? lap.sample_range[1]-lap.sample_range[0] : Number(lap.end_pct || 0)-Number(lap.start_pct || 0),index,
  ];
  const higher=(a,b)=>{for(let i=0;i<a.length;i++){if(a[i]!==b[i])return a[i]>b[i];}return false;};
  laps.forEach((lap,index)=>{
    const key=String(lap.lap_number),score=rank(lap,index);
    counts.set(key,(counts.get(key)||0)+1);
    if(!preferred.has(key)||higher(score,preferred.get(key).score))preferred.set(key,{index,score});
  });
  return laps.map((lap,index)=>{
    const key=String(lap.lap_number),other=counts.get(key)>1 && preferred.get(key).index!==index;
    return {...lap,choiceValue:other?`segment:${key}:${index}`:key,otherSegment:other};
  });
}
