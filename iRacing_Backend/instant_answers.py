"""Answers to the driver's most common measured questions, built from prepared sentences.

Each answer is a list of whole sentences that already exist as cached clips
(radio_phrases), so it is spoken at once: no synthesis, no model. A question
this module cannot answer from measured values returns None and takes the
normal path.
"""
import math
import re

import radio_phrases
from race_engineer import rival_gap_current, rival_closing


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def sentence(key, **values):
    return radio_phrases.build(key, 0, **values)['text']


def gap_sentences(view, sides):
    found = []
    for side in sides:
        car = view.get(side)
        gap = number(car.get('gap_estimate_s')) if car else None
        if gap is None or not rival_gap_current(car) or car.get('on_pit_road') is not False:
            continue
        if .1 <= gap < 9.95:
            found.append(sentence(f'brief_gap_{side}', gap=gap))
        elif side == 'ahead' and gap <= 180:
            found.append(sentence('ahead_far', sec=gap))
    return found


def catch_sentences(view):
    """How the gap to the car ahead is moving and what closing it would take."""
    car = view.get('ahead')
    gap = number(car.get('gap_estimate_s')) if car else None
    if gap is None or gap > 180 or not rival_gap_current(car) or car.get('on_pit_road') is not False:
        return []
    found = gap_sentences(view, ['ahead'])
    change, line = number(car.get('gap_change_s_per_lap')), number(car.get('gap_at_line_s'))
    remaining = number(view.get('remaining_laps'))
    if rival_closing(car) and change is not None and change < 0 and line is not None:
        found.append(sentence('catch_rate', loss=-change))
        if math.ceil(line / -change) <= 30:
            found.append(sentence('catch_in', laps=math.ceil(line / -change)))
    elif remaining and remaining >= 2 and .05 <= gap / remaining <= 3:
        found.append(sentence('catch_need', loss=gap / remaining))
    return found if len(found) > 1 else []


def instant_answer(text, context, live=None):
    """(role, sentences) for a question answered from prepared sentences, else None."""
    from voice_intent_guards import handling_statement
    if handling_statement(text):
        return None
    compact = ''.join((text or '').split())
    snapshot = context.get('snapshot') or {}
    view = context.get('pit_wall') or {}
    racing = bool(view.get('active'))
    if any(word in compact for word in ('이론', '최적랩', '구간최고')) and live is not None:
        best = live.lap_sectors.theoretical()
        if best:
            parts = [sentence('label_theoretical'), sentence('lap_time_read', lap=best['lap_s'])]
            if best['gain_s'] >= .1:
                parts.append(sentence('theoretical_gain', loss=best['gain_s']))
            return 'spotter', parts
        return None
    if racing and any(word in compact for word in ('따라잡', '닿을', '잡을수', '추격')):
        parts = catch_sentences(view)
        return ('race', parts) if parts else None
    if racing and any(word in compact for word in ('간격', '몇초차', '몇초야', '차이얼마', '얼마나떨어', '얼마나벌어')) and not re.search(r'\d+위', compact):
        sides = ['ahead'] if '앞' in compact and '뒤' not in compact else ['behind'] if '뒤' in compact and '앞' not in compact else ['ahead', 'behind']
        parts = gap_sentences(view, sides)
        return ('race', parts) if parts else None
    if racing and any(word in compact for word in ('피트하면', '들어가면', '복귀', '나오면')):
        # Where a stop now brings us out, and the car we would come out nearest to.
        parts = [sentence('pit_rejoin', pos=view['rejoin_class_position_estimate'])] if view.get('rejoin_class_position_estimate') else []
        close = view.get('rejoin_close')
        if close and close.get('class_position'):
            parts.append(sentence('rejoin_ahead_of' if close['margin_s'] >= 0 else 'rejoin_behind', pos=close['class_position']))
            if abs(close['margin_s']) >= .1:
                parts.append(sentence('rejoin_margin', gap=abs(close['margin_s'])))
            if close.get('stint_laps'):
                parts.append(sentence('stint_that', laps=close['stint_laps']))
        return ('strategy', parts) if parts else None
    if racing and any(word in compact for word in ('스틴트', '몇랩탔', '몇바퀴탔', '피트몇번', '몇번피트', '피트했어', '피트했나')):
        sides = ['ahead'] if '앞' in compact and '뒤' not in compact else ['behind'] if '뒤' in compact and '앞' not in compact else ['ahead', 'behind']
        stops = any(word in compact for word in ('몇번', '피트했'))
        own_stint, parts = view.get('own_stint_laps'), []
        for side in sides:
            car = view.get(side)
            if not car:
                continue
            if stops and car.get('stops') is not None:
                parts.append(sentence(f'stops_{side}', times=car['stops']) if 1 <= car['stops'] <= 10
                             else sentence(f'stops_none_{side}') if car['stops'] == 0 else None)
            elif not stops and car.get('stint_laps') and car['stint_laps'] <= 60:
                parts.append(sentence(f'stint_{side}', laps=car['stint_laps']))
                if own_stint is not None and 3 <= abs(car['stint_laps'] - own_stint) <= 40:
                    parts.append(sentence('stint_more' if car['stint_laps'] > own_stint else 'stint_less', laps=abs(car['stint_laps'] - own_stint)))
        parts = [part for part in parts if part]
        return ('strategy', parts) if parts else None
    if any(word in compact for word in ('순위', '몇등', '몇위')) and not re.search(r'\d+위', compact):
        position = number(snapshot.get('position_confirmed')) if 'position_confirmed' in snapshot else number(snapshot.get('class_position'))
        return ('spotter', [sentence('position_now', pos=position)]) if position and position > 0 else None
    if racing and any(word in compact for word in ('몇랩남', '남은랩', '랩얼마나')) and view.get('finish_laps_to_go'):
        # The counted distance to the flag: one number, no maybes.
        return 'strategy', [sentence('laps_to_go', laps=view['finish_laps_to_go'])]
    if any(word in compact for word in ('남은시간', '얼마나남', '몇분남', '시간얼마', '몇랩남')):
        left, laps = number(snapshot.get('session_time_remaining_s')), number(snapshot.get('session_laps_remaining'))
        if laps is not None and 1 <= laps <= 200 and '랩' in compact:
            return 'spotter', [sentence('laps_left', laps=laps)]
        if left is not None and 0 < left < 60:
            from radio_audio import SHORT_TIME
            return 'spotter', [SHORT_TIME]
        if left is not None and 60 <= left < 86400 and left // 60 < 600:
            return 'spotter', [sentence('time_left', min=left // 60)]
        return None
    if any(word in compact for word in ('랩타임', '랩기록')):
        best = any(word in compact for word in ('최고', '베스트', '가장빠른'))
        value = number(snapshot.get('lap_best_s' if best else 'lap_last_s'))
        if value is not None and 0 < value < 3600:
            return 'spotter', [sentence('personal_best_read' if best else 'lap_time_read', lap=value)]
    return None
