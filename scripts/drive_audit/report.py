"""Human-readable triage and machine-readable session evidence."""
from collections import Counter
import csv
import json

LABELS = {'iracing':'iRacing','lmu':'LMU'}
TOPICS = dict(formation='포메이션',lap_time='랩타임',yellow='일반 옐로',fcy='전 구간 주의',
              green='출발 그린',pit_enter='피트 진입',pit_exit='피트 이탈',
              hazard_off_ahead='전방 트랙 밖',hazard_slow_ahead='전방 정차·저속',tires_ok='타이어 적정',
              left='왼쪽',right='오른쪽',both='양쪽',clear_left='왼쪽 해제',clear_right='오른쪽 해제')
RECEIVE = dict(receive_stale='원천 갱신 지연', receive_backend_peak='처리 간격 최대값',
               receive_feedback_delay='진단 생성 후 서버 기록 시차', receive_connection='연결 상태',
               receive_feedback_unconfirmed='진단 저장 미확인', receive_feedback_loss='진단 대기열 폐기 기록',
               receive_stale_frame='오래된 프레임',receive_transport_delay='전송 지연 추정')


STATUS = dict(observed='맞음',review='결함 의심',limited='한 랩분 초과',unknown='미검증',error='재생 오류')


def replays(runs):
    """Show fuel advice separately for each learning condition."""
    races_run = [r for r in runs if r.get('session')=='Race']
    lines = ['## 연료 추천', '',
             '현재 코드로 경기를 다시 재생한 결과입니다. 미검증은 확인할 자료가 부족하다는 뜻입니다.', '',
             '| 항목 | 경기 | ' + ' | '.join(STATUS.values()) + ' |', '|---|---:|' + '---:|'*len(STATUS)]
    cases, rows = {}, []
    for r in races_run:
        for e in r.get('fuel', ()):
            if e['details'].get('source') == 'history':
                continue
            case = e['details'].get('condition') or '재생하지 못함'
            cases.setdefault(case,Counter())[e['status']] += 1
            if e['status'] != 'unknown':
                rows.append((r,e))
    for case,found in cases.items():
        lines.append(f'| 연료 · {case} | {sum(found.values())} | ' + ' | '.join(str(found[s]) for s in STATUS) + ' |')
    if rows:
        lines += ['', '| 실행 | 트랙 | 항목 | 조건 | 결과 | 내용 |', '|---|---|---|---|---|---|']
        for r,e in rows:
            d = e['details']
            facts = (f" 추천 {d['recommended_l']} L, 필요 {d['needed_l']} L." if d.get('needed_l') is not None else
                     f" {d['error']} {d['location']}" if 'error' in d else '')
            if d.get('hidden_s'):
                facts += f" 진입 {d['hidden_s']}초 전부터는 화면에 없었습니다."
            case = d.get('condition') or '-'
            lines.append(f"| {r['run'][:8]} | {r['track']} | 연료 | {case} | "
                         f"{STATUS[e['status']]} | {e['reason']}{facts} |")
    return lines + ['']


def write(report, folder):
    folder.mkdir(parents=True,exist_ok=False)
    (folder/'result.json').write_text(json.dumps(report,ensure_ascii=False,allow_nan=False),encoding='utf8')
    lines = ['# 두 게임 주행 무전 검증', '', '## 수신 지연 우선 확인','',
             '최초 지연 원인과 긴 경기의 연속성은 미확인입니다. 수신 관련 검토 대상 세션은 다음과 같습니다. '
             '보관 표본 사이의 간격만으로 실제 수신 장애를 확정할 수 없습니다.', '']
    groups = {key:[r for r in report['runs'] if r['game']==key and 'error' not in r] for key in LABELS}
    lines[2:2] = replays([r for runs in groups.values() for r in runs])
    for game,runs in groups.items():
        receive = Counter(x for r in runs for x in {e['kind'] for e in r['delivery']
                          if e['kind'].startswith('receive_') and e['status'] in ('review','conflict')})
        lines.append(f"- {LABELS[game]}에서 상태 기록이 있는 세션은 {sum(bool(r['coverage']['health']) for r in runs)}개입니다. "
                     + (', '.join(f'{RECEIVE.get(k,k)} {n}개' for k,n in sorted(receive.items())) or '추가 신호 미관측'))
    lines += ['', '## 자료 범위', '', '파일을 읽지 못했거나 코드가 실행 중 변경된 경우 전체 검증을 보류합니다.',
              '', '| 게임 | 읽은 세션 | 레이스 | 채점과 교통 모두 있음 | 시작 기록 있음 | 타이어 기록 있음 |',
              '|---|---:|---:|---:|---:|---:|']
    for game,runs in groups.items():
        lines.append(f"| {LABELS[game]} | {len(runs)} | {sum(r['session']=='Race' for r in runs)} | "
                     f"{sum(bool(r['coverage']['traffic'] and r['coverage']['timing']) for r in runs)} | "
                     f"{sum(bool(r['feedback'].get('started')) for r in runs)} | {sum(bool(r['coverage']['tires']) for r in runs)} |")
    lines += ['',f"입력·실행 오류 {len(report['errors'])+sum('error' in r for r in report['runs'])}건. "
              '자료 선별 내역은 result.json의 inputs에 있습니다. 같은 게임·실행의 중복 입력은 항목별로 한 자료를 선택합니다. '
              '전체 교통·채점 기록과 더 긴 이력을 우선합니다. 선택되지 않은 자료의 개별 사건은 빠질 수 있습니다. '
              '각 실행의 selection에서 원본별 행 수와 선택한 번호를 확인하세요. 번호는 0부터 시작합니다.', '',
              '## 같은 자료의 이전 결과와 비교', '']
    if not report['baseline']:
        lines.append('기준 결과 미지정. 이번 결과를 다음 변경의 기준으로 사용할 수 있습니다.')
    else:
        for game in groups:
            counts = Counter(c['change'] for c in report['changes'] if c['game']==game)
            lines.append(f"- {LABELS[game]} " + (', '.join(f'{k} {v}' for k,v in counts.items()) or '변화 없음'))
        lines.append('lost는 기존 후보 소실, later는 즉시 랩 후보 0.25초 이상 지연, added는 새 후보입니다. '
                     '변화 원인은 같은 사건의 안전 조건과 함께 검토하세요.')
    lines += ['', '## 실제 주행과 모의 재생', '',
              '이 결과에는 예전 실행 버전도 포함됩니다. LMU 일반 옐로 등 당시 발화와 현재 억제 정책의 차이는 '
              '기존 버전의 동작 차이일 수 있습니다. 모의 후보와 조건부 후보는 실제 청취 횟수가 아닙니다.', '',
              '왼쪽 다섯 열은 저장된 사건과 당시 안내의 대조입니다. 같은 시점의 시작 기록도 실제 청취를 보장하지 않습니다. '
              '검토 요청은 누락 확정 건수가 아닙니다. 억제는 현재 정책 기준입니다. 마지막 두 열은 현재 백엔드의 모의 후보와 입력 근거가 일부 빠진 조건부 후보입니다. '
              '모의 재생에는 음원 준비와 실제 출력이 없고, 한 포메이션 구간에도 여러 후보가 생길 수 있습니다.', '']
    for game,runs in groups.items():
        lines += [f"### {LABELS[game]}",'','| 항목 | 시작 관측 | 검토 | 정책 충돌 | 억제 | 불명 | 모의 후보 | 조건부 |',
                  '|---|---:|---:|---:|---:|---:|---:|---:|']
        expected = Counter((e['kind'],e['status']) for r in runs for e in r['expected'])
        sim = Counter(e['kind'] for r in runs for e in r['simulation'] if e['status']=='candidate')
        conditional = Counter(e['kind'] for r in runs for e in r['simulation'] if e['status']=='conditional')
        missing = sum(bool(e['details'].get('steering_missing')) for r in runs for e in r['simulation'] if e['kind']=='lap_time')
        for kind in TOPICS:
            columns = [expected[kind,s] for s in ('observed','review','conflict','blocked','unknown')]
            lines.append(f"| {TOPICS[kind]} | " + ' | '.join(map(str,columns)) + f" | {sim[kind]} | {conditional[kind]} |")
        no_steering = sum(r['coverage']['traffic'] > 0 and not r['coverage']['steering'] for r in runs)
        lines += ['',f'조향 표본이 없는 교통 기록 {no_steering}개. 조향 정보가 부족했던 즉시 랩타임 검사 {missing}건.']
        lines += ['', '### 확인할 세션 예시', '',
                  '포메이션·랩타임·정차 경고·타이어 안내를 우선 표시합니다. 전체 목록은 사건 파일에서 확인할 수 있습니다.', '',
                  '| 실행 | 트랙 | 세션 초 | 검토 항목 | 같은 구간의 현재 코드 |','|---|---|---:|---|---|']
        for topic in ('formation','lap_time','hazard_slow_ahead','hazard_off_ahead','tires_ok'):
            found = 0
            for r in sorted(runs,key=lambda r:r['source']):
                item = next((e for e in r['expected'] if e['kind']==topic and e['status'] in ('review','conflict')),None)
                if not item:
                    continue
                facts = item['details']
                model = {'candidate':'후보 있음','conditional':'조건부','blocked':'보류','not_seen':'후보 미관측'}.get(facts.get('model'),'불명')
                if 'ready_allows_ok' in facts:
                    model = '적정 허용' if facts['ready_allows_ok'] else '적정 차단'
                t = round(item['t'],2) if item['t'] is not None else '-'
                lines.append(f"| {r['run'][:8]} | {r['track']} | {t} | {TOPICS[topic]} | {model} |")
                found += 1
                if found == 2:
                    break
        lines.append('')
    lines += ['[세션별 범위](sessions.csv) · [세션별 사건과 근거](events.csv) · [변화 목록](changes.csv) · [전체 결과](result.json)', '',
              'events.csv의 delivery는 당시 전달, expected는 독립 사건 대조, simulation은 현재 코드의 가정 재생입니다. '
              '세션은 game과 run으로 구분하고 t는 세션 초를 뜻합니다. details의 count는 묶인 관측 수입니다. '
              '미확인과 후보만으로 통과를 선언하지 않습니다.']
    (folder/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    with (folder/'sessions.csv').open('w',encoding='utf-8-sig',newline='') as f:
        out = csv.writer(f)
        out.writerow(['game','run','session','track','versions','timing','traffic','health','events','tires','steering',
                      'historical_review','policy_conflicts','error'])
        for r in report['runs']:
            history = r.get('delivery',[])+r.get('expected',[])
            out.writerow([r['game'],r['run'],r.get('session'),' '.join(r.get('track','').split()).lstrip('-'),
                          ' '.join(r.get('versions',[])),*(r.get('coverage',{}).get(k) for k in
                          ('timing','traffic','health','events','tires','steering')),
                          sum(e['status']=='review' for e in history),sum(e['status']=='conflict' for e in history),
                          r.get('error')])
    with (folder/'events.csv').open('w',encoding='utf-8-sig',newline='') as f:
        out = csv.writer(f)
        out.writerow(['game','run','section','t','kind','status','reason','details'])
        for r in report['runs']:
            for section in ('delivery','expected','simulation','fuel'):
                for e in r.get(section,[]):
                    out.writerow([r['game'],r['run'],section,e['t'],e['kind'],e['status'],e['reason'],
                                  json.dumps(e['details'],ensure_ascii=False)])
    with (folder/'changes.csv').open('w',encoding='utf-8-sig',newline='') as f:
        out = csv.writer(f)
        out.writerow(['game','run','change','details'])
        for c in report['changes']:
            out.writerow([c['game'],c['run'],c['change'],json.dumps(c,ensure_ascii=False)])
