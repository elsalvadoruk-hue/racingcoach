"""A single measured recommendation, timed by actual audio delivery, not enqueue."""
from live_controls import finite
from collections import deque

FIELDS={'brake_bias':'brake_bias','tc':'tc_setting','abs':'abs_setting'}
FIELDS.update({k:k for k in ('front_arb','rear_arb','rear_wing','pressure_lf','pressure_rf','pressure_lr','pressure_rr')})
LABELS={'brake_bias':'BBAL','tc':'TC','abs':'ABS'}
DIRECTIONS={'forward':'앞쪽으로','more':'개입 늘리기','less':'낮추기','raise':'높이기'}
REPEAT_SECONDS = 600


def _screen_observation(item):
    return item.get('screen_only') and not item.get('setup')


def _measured_bias(value):
    # The SDK reports single-precision percentages. Preserve off-grid readings.
    if value is None:
        return None
    hundredth=round(value,2)
    if 0<hundredth<100 and abs(value-hundredth)<=0.000005:
        return hundredth
    return value


def target_value(item,sample,capabilities):
    cap=capabilities.get(item['control']) or {}
    current=finite(sample.get(FIELDS.get(item['control'],'')))
    low,high,step=(finite(cap.get(k)) for k in ('min','max','step'))
    if item['control']=='brake_bias':
        current=_measured_bias(current)
        low,high=_measured_bias(low),_measured_bias(high)
    direction=cap.get('increase_direction')
    if (current is None or None in (low,high,step) or not low<=current<=high or step<=0
            or cap.get('button_adjustable') is not True): return None
    sign=(1 if item['action']=='forward' else direction if item['action'] in ('more','raise')
          else -direction if direction in (-1,1) and item['action'] in ('less','lower') else None)
    if sign not in (-1,1): return None
    target=round(current+sign*step,6)
    return target if low<=target<=high else None


class ControlRecommendations:
    def __init__(self, radio=None):
        self.radio=radio
        self.reset()
    def reset(self):
        self.sent={};self.pending={};self.active=None;self.applied_samples=0;self.last_sample=None
        self.observation_shown_at = {}
        self.external={}
        self.external_done=deque(maxlen=128)
        self.bias_values=set();self.bias_previous=None;self.bias_deltas=[]

    def cancel(self):
        """Cockpit/link loss cancels display but preserves both histories for this run."""
        self.pending.clear();self.active=None;self.applied_samples=0;self.last_sample=None
        self.external.clear()

    def available(self, control, now, *, screen_only=False):
        # Spoken advice and actionable trials still limit every path. A general
        # observation only limits more displays, including silent corner trials.
        last = self.sent.get(control, -1e9)
        if screen_only:
            last = max(last, self.observation_shown_at.get(control, -1e9))
        return now - last >= REPEAT_SECONDS

    def occupied(self, owner=None):
        return bool(self.active or self.pending or any(owner is None or v.get('owner')!=owner for v in self.external.values()))

    def blocks_action(self, owner=None):
        """A factual observation may yield to a supported trial without consuming it."""
        return bool((self.active and self.active.get('action') != 'observe') or self.pending
                    or any(owner is None or v.get('owner')!=owner for v in self.external.values()))

    def reserve_external(self, identifier, control, corner=None, expires_at=None, owner=None):
        if identifier not in self.external and identifier not in self.external_done and len(self.external)<16:
            self.external[identifier]=dict(control=control,corner=corner,owner=owner,expires_at=expires_at,started=False)

    def _track(self, event, *, external=None, item=None):
        """Reuse the bounded radio receipt without resetting another consumer."""
        radio=self.radio
        if (radio is None or not radio.run_id or event.get('run_id')!=radio.run_id
                or not any(e is event for e in radio.pending)):
            return
        receipt=radio._deliveries.get(event['id'])
        if event.get('_control_delivery_tracked'):
            return  # Evicted evidence must not be reconstructed.
        event['_control_delivery_tracked']=True
        if receipt is None:
            radio.track_delivery(event)
            receipt=radio._deliveries[event['id']]
        if receipt['run_id']==radio.run_id and 'control_delivery' not in receipt:
            receipt['control_delivery']=dict(external=external, item=dict(item) if item else None,
                                            original_expires_at=event['expires_at'], started=False, terminal=False)

    def _receipt(self, identifier):
        receipt=self.radio._deliveries.get(identifier) if self.radio is not None else None
        return (receipt.get('control_delivery') if receipt and receipt['run_id']==self.radio.run_id else None)

    def reconcile(self, radio, now):
        """One reservation contract for existing specialized control producers."""
        keys={'control_bias_corner':'brake_bias','control_tc_wheelspin':'tc','control_tc_exit':'tc',
              'control_abs_wet_map':'abs','control_abs_more':'abs','control_bias_forward':'brake_bias',
              'control_tc_more':'tc'}
        pending=set()
        for event in radio.pending:
            if event.get('group')!='control_advice' or event.get('control_recommendation'):
                continue
            tracked=self._receipt(event['id'])
            if tracked and tracked['terminal']:continue
            control=keys.get(event.get('key'))
            if control and radio.valid(event,now):
                pending.add(event['id'])
                condition=event.get('condition')
                owner=(condition[1][0] if condition and condition[0]=='corner_bias' else None)
                self.reserve_external(event['id'],control,expires_at=event['expires_at'],owner=owner)
                external=self.external.get(event['id'])
                if external is not None:self._track(event,external=external)
        self.external={k:v for k,v in self.external.items()
                       if (v.get('expires_at') is None or now<v['expires_at'])
                        and (k in pending or v['started'] or self._receipt(k))}

    def capabilities(self, sample):
        """Only observed BB steps inside values the driver actually reached.

        The SDKs expose current maps, not their intervention order, keyboard step,
        or vehicle-specific limits. Map numbers never supply those missing facts.
        """
        value=finite(sample.get('brake_bias'))
        if value is not None and 0 < value < 100:
            value=_measured_bias(value)
            if self.bias_previous is not None and value != self.bias_previous:
                delta=round(abs(value-self.bias_previous),6)
                self.bias_deltas=(self.bias_deltas+[delta])[-12:]
            self.bias_previous=value
            if len(self.bias_values)<128:self.bias_values.add(value)
        if len(self.bias_deltas)<2:return {}
        step=min(self.bias_deltas)
        # Repeated equal transitions reduce the chance of treating a jump as one click.
        if sum(abs(d-step)<1e-6 for d in self.bias_deltas)<2:return {}
        return {'brake_bias':dict(min=min(self.bias_values),max=max(self.bias_values),
                step=step,button_adjustable=True,source='OBSERVED_TRANSITIONS')}

    def choose(self,advice,sample,capabilities,now):
        if self.occupied():return None
        choices=[a for a in advice if (a.get('call') or a.get('screen_only'))
                 and self.available(a['control'], now, screen_only=_screen_observation(a))
                 and (not a.get('setup') or now-self.sent.get('_setup',-1e9)>=REPEAT_SECONDS)]
        if not choices:return None
        item=dict(min(choices,key=lambda a:({'brake_bias':0,'tc':1,'abs':2}.get(a['control'],3))))
        if item.get('setup'):return item
        item.update(name=LABELS[item['control']],current=finite(sample.get(FIELDS[item['control']])),
                    target=target_value(item,sample,capabilities),timing='live',unit='%' if item['control']=='brake_bias' else '',
                    direction=DIRECTIONS.get(item['action'],'설정 확인'))
        cap=capabilities.get(item['control']) or {}
        item['step']=finite(cap.get('step'))
        if item.get('screen_only'):
            item.update(target=None,initial=item['current'],direction='변경 권장 없음',level='A')
        return item

    def queued(self,event,item):
        if event:
            self.pending[event['id']]=dict(item)
            self._track(event,item=item)

    def present(self,item,now):
        """Only a general observation can leave independent voice advice available."""
        self.active={**item,'id':f'setup-screen:{now}', 'shown_at':now,'expires_at':now+30,
                     'delivery':'screen','state':'suggested'}
        if _screen_observation(item):
            self.observation_shown_at[item['control']] = now
        else:
            self.sent[item['control']]=now
            if item.get('setup'):self.sent['_setup']=now
        self.applied_samples=0;self.last_sample=None

    def delivery(self,event_id,status,now):
        tracked=self._receipt(event_id)
        if self.radio is not None and not tracked:return
        if tracked and tracked['terminal']:
            # A late positive from a retired control attempt may invalidate its
            # sibling, but cannot revive the card or spend the cooldown twice.
            attempt = self.radio._deliveries.get(event_id, {}).get('control_attempt')
            external = tracked['external']
            if (external and not tracked['started'] and attempt and attempt.started_id == event_id
                    and status in ('started','completed')):
                self.sent[external['control']] = now
                tracked['started'] = True
            return
        if status not in ('started','completed','failed','expired','cancelled','muted','interrupted'):return
        first_start=not tracked or not tracked['started']
        if tracked:
            if status=='started' and not first_start:return
            if status in ('started','completed'):tracked['started']=True
            if status!='started':tracked['terminal']=True
        external=tracked['external'] if tracked else self.external.get(event_id)
        if external:
            if status in ('started','completed') and not external['started']:
                external['started']=True
                external['expires_at']=now+30
                self.sent[external['control']]=now
            if status in ('completed','failed','expired','cancelled','muted','interrupted'):
                self.external.pop(event_id,None)
                self.external_done.append(event_id)
            return
        item=tracked['item'] if tracked else self.pending.get(event_id)
        if not item:return
        if status=='started':
            if self.active and self.active.get('id')==event_id:return
            self.sent[item['control']]=now;self.applied_samples=0;self.last_sample=None
            if item.get('setup'):self.sent['_setup']=now
            # Retain past hearing, but do not resurrect an expired opportunity's card.
            if not tracked or (event_id in self.pending and now<tracked['original_expires_at']):
                self.active={**item,'id':event_id,'shown_at':now,'expires_at':now+30}
        elif status in ('failed','expired','cancelled','muted'):
            self.pending.pop(event_id,None)
            if self.active and self.active['id']==event_id:self.active=None
        elif status in ('completed','interrupted'):self.pending.pop(event_id,None)

    def observe(self,sample,now,pending_ids):
        self.pending={k:v for k,v in self.pending.items()
                      if (k in pending_ids or (receipt:=self._receipt(k)) and not receipt['terminal']
                          and now<receipt['original_expires_at'])
                      and sample.get(v.get('field') or FIELDS[v['control']]) == v['initial']}
        a=self.active
        if not a:return
        if (now>=a['expires_at'] or sample.get('is_replay') is not False
                or sample.get('on_track') is False or sample.get('session_state') in (5,6)
                or a.get('setup') and sample.get('setup_fixed') is not False):
            self.active=None;return
        field=a.get('field') or FIELDS[a['control']]
        current=finite(sample.get(field))
        # Only distinct telemetry samples can confirm the change. Unknown is not success.
        stamp=finite(sample.get('session_time'))
        if stamp is None or stamp==self.last_sample:return
        if ((self.last_sample is not None and stamp < self.last_sample)
                or sample.get('input_fresh') is False or sample.get('input_after_gap')
                or sample.get('input_held') or sample.get('input_stale') or sample.get('input_rewound')
                or sample.get('input_retransmitted')):
            self.applied_samples = 0
            return
        self.last_sample=stamp
        if not field.endswith('_raw'):a['current']=current
        target=finite(a.get('target'))
        initial=finite(a.get('initial'))
        if a.get('timing')=='pit':
            # A next-stop reservation is not installation. Keep this 30-second
            # card even if the requested or garage value already equals target.
            pending=finite(sample.get(a.get('pending_field')))
            matched=target is not None and pending is not None and abs(pending-target)<.05
            self.applied_samples=self.applied_samples+1 if matched else 0
            if self.applied_samples>=2:a['state']='reserved'
            elif not matched:a['state']='suggested'
            return
        if current is not None and initial is not None:
            opposite=(target is not None and (current-initial)*(target-initial)<-1e-6)
            unknown_map_changed=(target is None and a['control']!='brake_bias' and current!=initial)
            if opposite or unknown_map_changed:
                self.active=None;return
        if target is not None:
            tolerance=max(1e-6,(a.get('step') or .001)*.05)
            matched=current is not None and abs(current-target)<=tolerance
        else:
            # With no verified map there is no numeric target to invent. A forward BB
            # change can still be confirmed directly from the measured front percentage.
            matched=(a['control']=='brake_bias' and current is not None and
                     initial is not None and current>initial)
        self.applied_samples=self.applied_samples+1 if matched else 0
        if self.applied_samples>=2:self.active=None

    def view(self): return dict(self.active) if self.active else None
