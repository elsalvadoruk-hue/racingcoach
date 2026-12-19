"""One driver-operated change and its next comparable passage. No game writes."""
from control_evidence import common_braking, comparable_input, fresh, mechanical_settings, number


FIELDS = {'tc':'tc_setting', 'abs':'abs_setting', 'brake_bias':'brake_bias'}
LABELS = {'tc':'TC', 'abs':'ABS', 'brake_bias':'앞 바이어스'}


def _same(a,b):
    return number(a) is not None and number(b) is not None and abs(a-b) <= .00002


def _other(s, control):
    return tuple(s.get(field) for kind, field in FIELDS.items() if kind != control) + (
        s.get('tire_compound'), s.get('track_wetness'), s.get('session_num'),
        s.get('incidents'), s.get('tire_set_id'), mechanical_settings(s))


class ControlFollowup:
    """Bounded by one active trial. Successful playback alone is never application."""
    def __init__(self):
        self.current = self.notice = None
        self.blocked = set()

    def begin(self, card, sample, reference):
        control = card['control']
        if control not in FIELDS or card.get('target') is None or self.current:
            return
        key = (card['corner'], control, card['lap'])
        if key[:2] in self.blocked:
            return
        self.current = dict(key=key, control=control, id=card['id'], initial=card['initial'],
            target=card['target'], other=_other(sample,control), reference=reference,
            level=card['level'], applied=False, match_at=None, last=sample.get('session_time'),
            opportunity=card.get('opportunity',card['id']), entry=card.get('entry'), expires_at=card['expires_at'])
        self.notice = card if 'opportunity' in card else None

    def cancel(self,s,now,log):
        if self.current:
            self._finish(self.current, 'inconclusive', s, now, log)
        self.notice = None

    def _finish(self, row, stage, sample, now, log):
        log.trace(row['control'],row['opportunity'],stage,sample,row['level'])
        self.notice = None
        if stage=='worse':
            self.blocked.add(row['key'][:2])
            label = LABELS[row['control']]
            self.notice = dict(id=row['id']+'/stop',text=f'{label} 시험 중단. 여유 있을 때 원래 {row["initial"]:g}로 복귀하세요.',
                               action='stop',control=row['control'],delivery='screen',timing='corner',shown_at=now,
                               expires_at=now+15, target=row['initial'],initial=row['target'],
                               other=row['other'],lap=sample.get('lap_number'),level=row['level'])
        self.current = None

    def observe(self,s,now,log):
        row = self.current
        if self.notice:
            item = self.notice
            if (now >= item['expires_at'] or not _same(s.get(FIELDS[item['control']]),item['initial'])
                    or not fresh(s) or s.get('setup_fixed') is not False
                    or item.get('action') == 'stop' and (s.get('lap_number') != item['lap']
                            or _other(s,item['control']) != item['other'])):
                self.notice = None
        if row is None:
            return
        t = number(s.get('session_time'))
        if t is None or row['last'] is None:
            self._finish(row,'inconclusive',s,now,log)
            return
        control = row['control']
        if (not 0<=t-row['last']<=.2 or not fresh(s) or s.get('on_track') is not True
                or s.get('is_replay') is not False or s.get('on_pit_road') is not False
                or s.get('session_state')!=4 or s.get('setup_fixed') is not False
                or row['other']!=_other(s,control)):
            self._finish(row,'inconclusive',s,now,log)
            return
        if t==row['last']:
            return
        row['last']=t
        current = s.get(FIELDS[control])
        if row['applied']:
            if not _same(current,row['target']) or (s.get('lap_number') or 0)>row['key'][2]:
                self._finish(row,'inconclusive',s,now,log)
            return
        missed = (row['entry'] is not None and (
            s.get('lap_number') is None or s.get('distance_pct') is None or s['lap_number']>row['key'][2]
            or s['lap_number']==row['key'][2] and s['distance_pct']>=row['entry']))
        if now>=row['expires_at'] or missed:
            self._finish(row,'not_applied' if row['match_at'] is None else 'inconclusive',s,now,log)
        elif _same(current,row['initial']):
            row['match_at']=None
        elif not _same(current,row['target']):
            self._finish(row,'inconclusive',s,now,log)
        elif row['match_at'] is None:
            row['match_at']=t
        elif t-row['match_at']>=.03:
            row['applied']=True
            log.trace(control,row['opportunity'],'applied',s,row['level'])
            return control,(row['initial'],row['target'],row['key'][0])

    def passage(self,after,s,now,log):
        row=self.current
        if not row or not row['applied'] or after['window']!=row['key'][0] or after['lap']<row['key'][2]:
            return
        before = row['reference']
        control = row['control']
        if (not before or after['lap']!=row['key'][2] or after['lap']<=before['lap'] or not after['unchanged']
                or control not in after['engaged'] or control not in before['engaged']
                or control not in after['measured'] or control not in before['measured']
                or not _same(before['controls'].get(control),row['initial'])
                or not _same(after['controls'].get(control),row['target'])
                or after['mechanical']!=before['mechanical']
                or None in before['condition'] or None in after['condition']
                or after['condition'][2:]!=before['condition'][2:]
                or abs(after['fuel']-before['fuel'])>6 or abs(after['temp']-before['temp'])>3
                or abs(after['entry']-before['entry'])>1.5
                or not comparable_input(before,after,control)
                or any(not _same(after['controls'].get(k),before['controls'].get(k)) for k in FIELDS if k!=control)):
            self._finish(row,'inconclusive',s,now,log)
            return
        a,b = before['metrics'],after['metrics']
        symptom = 'spin_s' if control=='tc' else 'lock_s'
        worse = (b['time_s']-a['time_s'] > max(.1,b['time_error_s']+a['time_error_s'])
                 or b['end_speed']<a['end_speed']-1 or b['corrections']>a['corrections']
                 or b[symptom]>a[symptom]+.15 or b['lift']>a['lift']+.15)
        resolved = a[symptom]-b[symptom]>.15
        if control=='brake_bias' and before.get('braking') and after.get('braking'):
            x,y = before['braking'],after['braking']
            # Comparable inputs were checked above. Include a lock before
            # the mapped entry, even if lock_s inside the corner is zero.
            worse |= (y['distance']>x['distance']+5
                      or y['axle'] is not None and y['axle'] != x['axle'])
            resolved = x['axle'] is not None and y['axle'] is None and b['lock_s'] < .15
        elif control != 'tc':
            comparison = common_braking(before,after)
            if comparison:
                first, last = comparison
                worse |= last[0] > first[0] + max(3., first[0]*.05)
            elif not worse:
                self._finish(row,'inconclusive',s,now,log)
                return
        # A single improvement is a recheck, not a confirmed preference.
        self._finish(row,'worse' if worse else 'no_repeat' if resolved else 'recheck',s,now,log)
