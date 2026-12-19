"""Hidden native rendering and lifecycle for offline slip delivery frames.

No live controller, Tk mainloop, SDK, persistence, or audio is opened here. A
caller advances the replay clock even when the telemetry packet is unchanged.
"""
from __future__ import annotations

import base64
from copy import deepcopy
import io

from slip_history import finite
from slip_events import clean_presentation
if __package__:
    from .overlay_slip import draw_slip
    from .overlay_theme import COLORS
else:
    from overlay_slip import draw_slip
    from overlay_theme import COLORS


class NativeSlipReplay:
    """Apply delivered replay frames; expiry restores the complete original HUD."""

    def __init__(self, hud):
        self.hud = hud
        self.active = None
        self.last_now = None
        self.initialized = False
        self.minimum_epoch = 0
        self.last_epoch = -1
        self.last_lap = None

    def _frame(self, active, now):
        if finite(now) is None or now < 0 or not isinstance(active, dict):
            return None
        presentation = clean_presentation(active)
        until, exit_at = finite(active.get('until')), finite(active.get('exit_at'))
        if (presentation is None or presentation['epoch'] < self.minimum_epoch
                or until is None or exit_at is None or not 0 <= exit_at <= now < until):
            return None
        duration = 1.5 if presentation['kind'] == 'border' else 3.
        deadline = exit_at + (2. if presentation['kind'] == 'border' else 30.)
        if until-now > duration+1e-9 or until > deadline+1e-9:
            return None
        packet = getattr(self.hud, 'live_view', {}) or {}
        practice = packet.get('practice') or {}
        if packet.get('race_result') or practice.get('phase') == 'RESULT' or packet.get('studio_session') == 'formation':
            return None
        return dict(presentation, until=until, exit_at=exit_at)

    def tick(self, active, now, *, base_changed=False):
        """Return the visible frame or None, redrawing only on actual changes.

        ``base_changed`` is required if the caller replaced the underlying
        telemetry or layout. Expiry and cancellation need no telemetry change.
        All methods must run on the thread that owns the supplied Tk HUD.
        """
        clock = finite(now)
        if clock is not None and self.last_now is not None and clock < self.last_now:
            # A repeated old packet must not reappear on the next forward tick
            # after a seek. Only a newly identified playback epoch may resume.
            self.minimum_epoch = max(self.minimum_epoch, self.last_epoch+1)
        frame = self._frame(active, now)
        if (frame and frame['epoch'] == self.last_epoch and self.last_lap is not None
                and frame['lap'] < self.last_lap):
            # Delayed lower-lap packets are a replay seek/discontinuity, too.
            self.minimum_epoch = max(self.minimum_epoch, self.last_epoch+1)
            frame = None
        if frame:
            self.last_lap = frame['lap']
            self.last_epoch = max(self.last_epoch, frame['epoch'])
            self.minimum_epoch = max(self.minimum_epoch, frame['epoch'])
        if not self.initialized or frame != self.active or base_changed:
            self.hud.draw()
            if frame:
                draw_slip(self.hud, frame)
            self.initialized = True
        self.active = frame
        self.last_now = now if clock is not None and now >= 0 else None
        return deepcopy(frame)

    def close(self):
        if self.active is not None:
            self.hud.draw()
        self.active = None
        self.last_now = None


def _capture(hud, appearance, ratio):
    from scripts.overlay_preview import canvas_svg
    width, height = hud.x(390), hud.y(150)
    back, _ = canvas_svg(hud, hud.background_canvas)
    front, texts = canvas_svg(hud, hud.canvas)
    image = ''
    if hud.native.frame is not None:
        stream = io.BytesIO()
        hud.native.frame.save(stream, format='PNG')
        x, y = hud.native.offset
        w, h = hud.native.frame.size
        encoded = base64.b64encode(stream.getvalue()).decode('ascii')
        image = f'<image x="{x}" y="{y}" width="{w}" height="{h}" href="data:image/png;base64,{encoded}"/>'
    clip = f'<defs><clipPath id="hud"><rect width="{width}" height="{height}" rx="{hud.px(6)}"/></clipPath></defs>'
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
           + clip + f'<g clip-path="url(#hud)"><g opacity="{appearance["background_opacity"]/100}">'
           + f'<rect width="{width}" height="{height}" fill="{COLORS["background"]}"/>{back}</g>'
           + f'<g opacity="{appearance["content_opacity"]/100}">{image}{front}</g></g></svg>')
    return dict(svg=svg, texts=texts, width=width/ratio, height=height/ratio,
                renderer='native-tk-v1', replay_only=True, live_enabled=False)


def render_replay_frames(value, frames):
    """Render at most 240 ``{at, active}`` frames on one hidden HUD.

    ``value`` has the same config/appearance/session/game fields as the ordinary
    preview. Its ``slip_preview`` option is ignored. Invalid active payloads
    restore the base drawing. A clock rewind clears the active frame; nonfinite
    or negative timeline clocks are an input error.
    """
    from scripts.overlay_preview import PreviewHud, sample_packet
    if not isinstance(frames, (list, tuple)) or len(frames) > 240:
        raise ValueError('Expected at most 240 native replay frames')
    for frame in frames:
        at = finite(frame.get('at')) if isinstance(frame, dict) else None
        if at is None or at < 0:
            raise ValueError('Native replay frames require nonnegative finite timestamps')
    packet = sample_packet(value['config'], value['session'], value['scene'], value['availability'], value['game'])
    appearance, ratio = value['appearance'], value['pixel_ratio']
    hud = PreviewHud(packet, appearance, ratio)
    renderer = NativeSlipReplay(hud)
    results = []
    try:
        for frame in frames:
            active = renderer.tick(frame.get('active'), frame['at'])
            results.append(dict(_capture(hud, appearance, ratio), at=frame['at'], active=bool(active), frame=active))
        return results
    finally:
        renderer.close()
        hud.fonts.clear()
        hud.root.destroy()
