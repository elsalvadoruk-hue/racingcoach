"""Actual chain windows share native samples without summing corner outcomes."""
from copy import deepcopy
from dataclasses import replace

import pytest

from slip_history import clean_pass
from slip_live_passes import SlipLivePassProducer,analyze_live_pass,corner_key
from slip_practical import _clean
from slip_shadow import SlipShadow
from test_slip_live_passes import IDENTITY,SETUP,sample,feed


CORNERS=[dict(id='T1',entry_pct=.201,apex_pct=.281,exit_pct=.381),
         dict(id='T2',entry_pct=.501,apex_pct=.581,exit_pct=.701)]


def captured(start=0):
    producer=SlipLivePassProducer()
    producer.configure(IDENTITY,'run-live',CORNERS,1000.,setup=SETUP)
    samples=[sample(i) for i in range(start,401)]
    for frame in samples:
        p=frame['distance_pct']
        frame['speed_mps']=40+20*p
        frame['brake']=.6 if p<.3 else (.9 if .45<p<.6 else 0)
        frame['throttle']=.7 if .31<p<.44 or p>.65 else 0
    jobs,invalid,complete=feed(producer,samples)
    return producer,jobs,invalid,complete


def chain_job(jobs):
    return next(job for job in jobs if job.window['kind']=='chain')


def test_chain_uses_full_spatial_window_and_final_exit_but_first_corner_slip():
    producer,jobs,_,_=captured()
    chain=chain_job(jobs)
    assert chain.kind=='outcome'
    assert len([job for job in jobs if job.window['kind']=='chain'])==1
    assert chain.corner['id']=='T1' and chain.final_corner['id']=='T2'
    measured=analyze_live_pass(chain)
    rows=measured['rows']
    assert rows
    for row in rows:
        assert row['metrics']['time_s']==pytest.approx((.951-.101)*20)
        assert row['metrics']['end_speed']==pytest.approx(40+20*.951)
        assert row['practical']['exit_speed_mps']==pytest.approx(40+20*.701)
        assert row['practical']['members']==['T1','T2']
        assert row['practical']['window_kind']=='chain'
        assert row['corner']==corner_key(chain.corner,chain.window)
        assert _clean(row)['practical']==row['practical']
        assert clean_pass(row)==row
        assert not row['checks']['full_window']
        assert not row['checks']['origin_verified']
        assert not row['checks']['geometry_verified']
    first=next(job for job in jobs if job.window['kind']=='corner' and job.corner['id']=='T1' and job.kind=='outcome')
    first_rows=analyze_live_pass(first)['rows']
    assert set(row['id'] for row in rows).isdisjoint(row['id'] for row in first_rows)
    assert rows[0]['metrics']['brake_release_m']==first_rows[0]['metrics']['brake_release_m']
    assert rows[0]['metrics']['time_s']>first_rows[0]['metrics']['time_s']


def test_chain_publication_preserves_latest_single_corner_and_history():
    producer,jobs,invalid,complete=captured()
    shadow=SlipShadow()
    corner_jobs=[job for job in jobs if job.window['kind']=='corner']
    shadow.process(shadow.job('run-live',dict(jobs=tuple(corner_jobs),invalidate_laps=invalid,
        completed_laps=complete),{},producer.status()))
    publication,question=deepcopy(shadow.publication),deepcopy(shadow.question)
    count=len(shadow.rows)
    shadow.process(shadow.job('run-live',dict(jobs=(chain_job(jobs),),invalidate_laps=(),
        completed_laps=()),{},producer.status()))
    assert shadow.publication==publication
    assert shadow.question==question
    assert len(shadow.rows)>count
    assert producer.question_position()['corner_id']=='T2'


@pytest.mark.parametrize('failure',['start','end','gap','incident','stint'])
def test_chain_missing_discontinuous_or_invalidated_window_cannot_qualify(failure):
    producer,jobs,_,_=captured()
    job=chain_job(jobs)
    frames=list(deepcopy(job.frames))
    if failure=='start': frames=frames[30:]
    if failure=='end': frames=frames[:-30]
    if failure=='gap':
        for frame in frames[30:]: frame['session_time']+=.3
    if failure=='stint': frames[30]['practical_stint_id']='f'*64
    altered=replace(job,frames=tuple(frames))
    shadow=SlipShadow()
    invalid=((producer.session,1),) if failure=='incident' else ()
    shadow.process(shadow.job('run-live',dict(jobs=(altered,),invalidate_laps=invalid,
        completed_laps=((producer.session,1),)),{},producer.status()))
    eligible=[row for row in shadow.rows.values() if _clean(row) and row['validity']=='VALID']
    assert eligible==[]


def test_late_chain_cannot_reappear_after_new_generation():
    producer,jobs,_,_=captured()
    shadow=SlipShadow()
    old=shadow.job('run-live',dict(jobs=(chain_job(jobs),),invalidate_laps=(),completed_laps=()),{},producer.status())
    shadow.reset()
    shadow.process(old)
    assert not shadow.rows
    assert shadow.publication is None
