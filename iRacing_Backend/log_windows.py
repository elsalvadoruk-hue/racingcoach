"""Bounded original-row windows for road log export, never live SDK work."""
from bisect import bisect_left
from collections import defaultdict, deque
import math


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def select_windows(header, rows, radio, width, windows=8, max_gap=.5):
    if not rows:
        return [], {}
    ranges, owner, events = [], {}, defaultdict(list)
    start = 0
    own_fields = header.get('own_fields') or []
    pit_index = own_fields.index('on_pit_road') if 'on_pit_road' in own_fields else None

    def pit(row):
        own = row.get('own') or []
        return own[pit_index] if pit_index is not None and pit_index < len(own) else None

    for i, row in enumerate(rows):
        if i:
            a, b = rows[i-1].get('t'), row.get('t')
            if not finite(a) or not finite(b) or not 0 < b-a <= max_gap:
                ranges.append((start, i))
                start = i
                events['gap'].extend((i-1, i))
            if pit(rows[i-1]) is not None and pit(row) is not None and pit(rows[i-1]) != pit(row):
                events['pit'].append(i)
    ranges.append((start, len(rows)))
    for a, b in ranges:
        for i in range(a, b):
            owner[i] = (a, b)
    axes = [([r.get('t') for r in rows[a:b]], a) for a, b in ranges]
    unaligned = 0
    for event in radio:
        t, key = event.get('session_time'), event.get('key') or ''
        kind = ('fuel' if key.startswith(('fuel_','pit_soon','pit_two','pit_window')) else
              'finish' if key in ('white','last_lap','finish','race_result') else
              'repair' if 'repair' in key or key in ('service_start','service_done','tow') else
              'radio_failure' if event.get('status') in ('failed','interrupted') else None)
        if kind is None or not finite(t):
            continue
        matches = []
        for ts, a in axes:
            if finite(ts[0]) and finite(ts[-1]) and ts[0] <= t <= ts[-1]:
                matches.append(a + bisect_left(ts, t))
        if len(matches) == 1:
            events[kind].append(matches[0])
        else:
            unaligned += 1
    chosen = []

    def add(index):
        if len(chosen) >= windows or any(a <= index < b for a, b in chosen):
            return
        start, stop = owner[index]
        lo = max(start, min(index-width//2, stop-width))
        chosen.append((lo, min(stop, lo+width)))

    add(0)
    add(len(rows)-1)
    groups = []
    for kind in ('fuel','finish','repair','radio_failure','pit','gap'):
        indices = deque(sorted(set(events[kind])))
        # Alternate late and early incidents; repeated calls cannot monopolize slots.
        spread = []
        while indices:
            spread.append(indices.pop())
            if indices:
                spread.append(indices.popleft())
        groups.append(spread)
    for depth in range(max(map(len, groups), default=0)):
        for group in groups:
            if depth < len(group):
                add(group[depth])
        if len(chosen) >= windows:
            break
    for i in range(windows):
        add(i*(len(rows)-1)//max(1, windows-1))
    merged = []
    for lo, hi in sorted(chosen):
        if merged and lo <= merged[-1][1] and owner[lo] == owner[merged[-1][0]]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    selected = [r for a, b in merged for r in rows[a:b]]
    return selected, dict(mode='event_windows', version='road-windows-v1', source_rows=len(rows),
        selected_rows=len(selected), omitted_rows=len(rows)-len(selected), source_segments=len(ranges),
        unaligned_radio_events=unaligned, complete_history=len(selected)==len(rows),
        segments=[dict(start=a, stop=b, t_start=rows[a].get('t'), t_end=rows[b-1].get('t')) for a, b in merged])
