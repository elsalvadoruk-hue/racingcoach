"""Private parent/child command transport; all Tk mutations stay on its UI thread."""
from __future__ import annotations
import base64
from itertools import chain, repeat
import json
import math
import queue
import struct
import sys

if __package__:
    from .overlay_theme import SCENES
    from .overlay_demo_data import GOAL_BY_KEY
else:
    from overlay_theme import SCENES
    from overlay_demo_data import GOAL_BY_KEY


# Keep receipt jitter below a quarter of the 30 Hz telemetry interval. Live
# packets paint on receipt instead of waiting for a second animation timer.
COMMAND_POLL_INTERVAL_MS = 8
COMPARISON_FIELDS = ('offset', 'brake', 'throttle', 'break', 'steering_deg')


def _comparison_channel(key, value, length=None):
    """The offset column defines the trace length, even when it ends in integer 0."""
    if isinstance(value, list):
        if length is not None and len(value) != length:
            raise ValueError('Invalid comparison columns')
        if key == 'break':
            valid = all(type(v) is bool for v in value)
        else:
            nullable = key != 'offset'
            valid = all((nullable and v is None) or type(v) is int
                        or (type(v) is float and math.isfinite(v)) for v in value)
        if valid:
            return value
        raise ValueError('Invalid comparison values')
    if not isinstance(value, dict):
        raise ValueError('Invalid comparison columns')
    # Ordinary empty lists are valid. A packed marker always describes data.
    if length and value.keys() == {'same'} and key in ('brake', 'throttle', 'steering_deg'):
        item = value['same']
        if item is None or (type(item) is float and item != 0 and math.isfinite(item)):
            return repeat(item, length)
    if length and key == 'break' and value.keys() == {'first'} and value['first'] is True:
        return chain((True,), repeat(False, length - 1))
    if key in ('offset', 'steering_deg') and 'f64le' in value:
        last_zero = key == 'offset' and value.get('last_zero') is True
        encoded = value['f64le']
        if len(value) != 1 + last_zero or not isinstance(encoded, str) or not encoded:
            raise ValueError('Invalid packed comparison column')
        try:
            raw = base64.b64decode(encoded, validate=True)
            count, remainder = divmod(len(raw), 8)
            if remainder or not count or (length is not None and count != length):
                raise ValueError
            items = struct.unpack(f'<{count}d', raw)
        except (ValueError, struct.error):
            raise ValueError('Invalid packed comparison column') from None
        if all(map(math.isfinite, items)):
            return items + (0,) if last_zero else items
    raise ValueError('Invalid comparison columns')


def _unpack_comparison_trace(trace):
    if not isinstance(trace, dict) or trace.keys() != set(COMPARISON_FIELDS):
        raise ValueError('Invalid comparison columns')
    offsets = _comparison_channel('offset', trace['offset'])
    channels = (_comparison_channel(key, trace[key], len(offsets)) for key in COMPARISON_FIELDS[1:])
    return [{'offset': offset, 'brake': brake, 'throttle': throttle, 'break': gap, 'steering_deg': steering}
            for offset, brake, throttle, gap, steering in zip(offsets, *channels, strict=True)]


def merge_display_patch(previous, changes):
    changes = dict(changes)
    if 'point_patch' in changes:
        drop, new = changes.pop('point_patch')
        changes['points'] = previous['points'][drop:] + new
    if 'comparison_rows' in changes:
        changes['comparison'] = {
            key: [dict(zip(COMPARISON_FIELDS, row)) for row in rows]
            for key, rows in changes.pop('comparison_rows').items()
        }
    if 'comparison_columns' in changes:
        traces = changes.pop('comparison_columns')
        if 'comparison' in changes or not isinstance(traces, dict) or set(traces) != {'reference', 'current'}:
            raise ValueError('Invalid comparison columns')
        changes['comparison'] = {key: _unpack_comparison_trace(data) for key, data in traces.items()}
    return {**previous, **changes}


class OverlayCommands:
    def read_commands(self):
        for line in sys.stdin:
            try:
                self.commands.put(json.loads(line))
            except ValueError:
                continue
        self.commands.put({"action": "close"})

    def publish_state(self, request_id=None, error=None):
        error = error or getattr(self, 'click_error', None)
        state = {"settings": self.appearance(), "goal": self.goal_key.get(),
                 "scene": self.scene.get(), "click_through": getattr(self, 'click_applied', False),
                 "mode": self.display_mode, "visible": self.hud_visible,
                 "card": ({key: self.live_view['card'].get(key) for key in ('id', 'kind', 'value')}
                          if self.hud_visible and self.live_view.get('card') and not self.live_view.get('practice') else None)}
        renderer = self.__dict__.get('slip_renderer')
        if renderer is not None:
            state['slip'] = renderer.status()
        if request_id is not None or state != self.last_published or error != getattr(self, 'last_error', None):
            self.last_error = error
            print(json.dumps({"state": state, "id": request_id, "error": error,
                              "comparison_columns": True, "packed_columns": True},
                       ensure_ascii=True, separators=(',', ':')), flush=True)
            self.last_published = state

    def poll_commands(self):
        if self.closed:
            return
        for _ in range(10):
            try:
                command = self.commands.get_nowait()
            except queue.Empty:
                break
            try:
                action, values = command.get("action"), command.get("values", {})
                if action == 'display':
                    self.display(values)
                elif action == 'display_patch':
                    if self.display_mode != 'live' or not self.hud_visible or not self.live_view:
                        raise ValueError('Live display baseline missing')
                    self.display(merge_display_patch(self.live_view, values))
                elif action == 'studio':
                    self.studio_config = values['config']
                    self.studio_session = values['session']
                    renderer = self.__dict__.get('slip_renderer')
                    if renderer is not None:
                        # A saved-off kind takes effect before the next sample.
                        active = renderer.active
                        if active and (values['config'].get('slip') or {}).get(active['kind']) is not True:
                            renderer.clear()
                    self.draw()
                elif action == "settings":
                    if self.settings_fixed.get():
                        raise ValueError("설정이 고정되어 있습니다. 먼저 고정을 해제하세요.")
                    for key in ("width", "height"):
                        if key in values:
                            self.set_size(key, values[key])
                    for key, layer in (("content_opacity", "content"), ("background_opacity", "background")):
                        if key in values:
                            self.set_opacity(layer, values[key])
                    self.root.update_idletasks()
                    self.move_inside(values.get("x", self.root.winfo_x()), values.get("y", self.root.winfo_y()))
                elif action == "fixed":
                    self.set_fixed(values["fixed"])
                elif action == "demo":
                    if "goal" in values:
                        self.manual_goal(GOAL_BY_KEY[values["goal"]].title)
                    if "scene" in values:
                        if values["scene"] not in dict(SCENES):
                            raise ValueError("알 수 없는 샘플 장면입니다.")
                        self.scene.set(values["scene"])
                        self.manual_scene()
                    if values.get("celebrate"):
                        self.preview_celebration()
                elif action == "close":
                    self.publish_state(command.get("id"))
                    self.close()
                    return
                else:
                    raise ValueError("알 수 없는 오버레이 조작입니다.")
                self.publish_state(command.get("id"))
            except (OSError, ValueError, KeyError) as error:
                self.publish_state(command.get("id"), str(error))
        self.publish_state()
        self.control_timer = self.root.after(COMMAND_POLL_INTERVAL_MS, self.poll_commands)
