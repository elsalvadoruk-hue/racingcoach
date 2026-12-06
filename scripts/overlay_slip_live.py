"""Native private-pipe slip lifecycle; no SDK, learning, settings or audio."""
from __future__ import annotations
import weakref

from slip_events import clean_presentation, IDENTITY
from slip_history import finite
from slip_practical import clean_practical_presentation

if __package__:
    from .overlay_slip import draw_slip
else:
    from overlay_slip import draw_slip


class NativeSlipLive:
    def __init__(self, hud):
        # The HUD owns its renderer. A strong reference back to the HUD would
        # retain its Tcl interpreter in a cycle after main-thread teardown;
        # unrelated worker GC could then destroy Tcl on the wrong thread.
        self._hud = weakref.ref(hud)
        self.active = None
        self.deadline = None
        self.received = None
        self.epoch = -1
        self.sequence = -1
        self.run_id = None
        self.game = None
        self.last_lap = None
        self.last_now = None
        self.minimum_epoch = 0
        self.seen = set()
        self.dirty = False

    @property
    def card_active(self):
        return self.active is not None and self.active['kind'] == 'card'

    def clear(self):
        self.dirty = self.dirty or self.active is not None
        self.active = None
        self.deadline = None

    def _time(self, now):
        current = finite(now)
        if current is None or current < 0:
            self.clear()
            return False
        if self.last_now is not None and current < self.last_now:
            self.minimum_epoch = self.epoch+1
            self.clear()
        self.last_now = current
        return True

    def receive(self, packet, now):
        if not self._time(now):
            return
        hud = self._hud()
        if hud is None:
            self.clear()
            return
        if not isinstance(packet, dict) or any(packet.get(key) is not None and not isinstance(packet[key], dict)
                                              for key in ('snapshot', 'practice', 'studio')):
            self.clear()
            return
        value = packet.get('slip')
        game = packet.get('game', 'iracing')
        snapshot = packet.get('snapshot') or {}
        practice = packet.get('practice') or {}
        if (packet.get('mode') != 'live' or packet.get('visible') is not True
                or not isinstance(value, dict) or type(value.get('schema_version')) is not int or value['schema_version'] not in (1, 2)
                or type(value.get('epoch')) is not int or not self.minimum_epoch <= value['epoch'] <= 2**31-1
                or type(value.get('sequence')) is not int or not 0 <= value['sequence'] <= 2**53-1
                or not isinstance(value.get('run_id'), str) or not 0 < len(value['run_id']) <= 256
                or value['run_id'] != packet.get('run_id')
                or game not in ('iracing', 'lmu') or value.get('game', 'iracing') != game):
            self.clear()
            return
        epoch, sequence = value['epoch'], value['sequence']
        if epoch < self.epoch or epoch == self.epoch and sequence < self.sequence:
            self.clear()
            return
        if epoch == self.epoch and (value['run_id'] != self.run_id or self.game is not None and game != self.game):
            self.minimum_epoch = self.epoch+1
            self.clear()
            return
        if epoch > self.epoch:
            self.clear()
            self.epoch, self.run_id = epoch, value['run_id']
            self.game = game
            self.sequence, self.last_lap = -1, None
            self.seen.clear()
        lap = snapshot.get('lap_number')
        if type(lap) is not int or not 0 <= lap <= 100000 or self.last_lap is not None and lap < self.last_lap:
            self.minimum_epoch = self.epoch+1
            self.clear()
            return
        if self.last_lap != lap:
            self.clear()
            self.seen.clear()
        self.last_lap = lap
        repeated = sequence == self.sequence
        if not repeated:
            self.sequence, self.received = sequence, now
        frame = value.get('active')
        preferences = (packet.get('studio') or {}).get('slip') or {}
        if not isinstance(preferences, dict):
            self.clear()
            return
        if (value.get('live_enabled') is not True or not isinstance(frame, dict)
                or snapshot.get('on_track') is not True or snapshot.get('on_pit_road') is not False
                or snapshot.get('is_replay') is not False or packet.get('race_result')
                or practice.get('phase') == 'RESULT' or packet.get('studio_session') == 'formation'
                or practice.get('five_successes') is True
                or getattr(hud, 'celebration_started', None) is not None):
            self.clear()
            return
        practical = value['schema_version'] == 2
        presentation = (clean_practical_presentation if practical else clean_presentation)(frame.get('presentation'))
        ttl = finite(frame.get('remaining_s'))
        if (presentation is None
                or not practical and (game != 'iracing' or presentation['source'] != 'IRACING_LIVE')
                or practical and presentation.get('game', 'iracing') != game
                or practical and (value.get('capability') != 'estimated_observation'
                                   or presentation.get('run_id') != value['run_id']
                                   or presentation['kind'] == 'border' and presentation['reference_state'] != 'range')
                or presentation['method'] not in ('body_rear_v1', 'body_beta_v1')
                or presentation['epoch'] != epoch or presentation['lap'] != lap
                or preferences.get(presentation['kind']) is not True or ttl is None
                or not 0 < ttl <= (3 if presentation['kind'] == 'card' else 1.5)+1e-9):
            self.clear()
            return
        if repeated:
            # Reapplying a merged baseline is not a fresh observation/lease.
            self.tick(now)
            return
        key = tuple(presentation[k] for k in IDENTITY)
        if self.active is not None and key == tuple(self.active[k] for k in IDENTITY):
            if self.active != presentation:
                self.clear()
            else:
                self.deadline = min(self.deadline, now+ttl)
                self.tick(now)
            return
        self.clear()
        if key in self.seen or len(self.seen) >= 128:
            return
        self.seen.add(key)
        self.active, self.deadline = presentation, now+ttl
        self.dirty = True

    def tick(self, now):
        if not self._time(now):
            return
        if self.active is not None and (now >= self.deadline or self.received is None or now-self.received >= 1):
            self.clear()

    def paint(self):
        # Called after an actual base redraw, never once per unchanged tick.
        hud = self._hud()
        if self.active is not None and hud is not None:
            draw_slip(hud, self.active, live_validated=self.active.get('schema_version') == 1,
                      live_observation=self.active.get('schema_version') == 2)
        self.dirty = False

    def commit(self):
        hud = self._hud()
        if self.dirty and hud is not None:
            hud.draw()

    def status(self):
        return dict(active=self.active is not None,
                    kind=self.active['kind'] if self.active else None,
                    epoch=self.epoch)
