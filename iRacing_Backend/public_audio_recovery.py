"""Equivalent prepared wordings for ten confirmed silent legacy public MP3s.

The immutable recordings remain on disk. These alternatives already exist in
the same voice and preserve the measured numbers, direction, and corner cause.
Custom recordings are independent of the affected public cache.
"""
RECOVERIES = {
    ('race', '클래스 19위. 선두와 2.5초 차.'): ('Charon', '현재 클래스 19위. 폴까지 2.5초.'),
    ('race', '클래스 30위. 선두와 1.8초 차.'): ('Charon', '현재 클래스 30위. 폴까지 1.8초.'),
    ('race', '현재 클래스 33위. 폴까지 2.9초.'): ('Charon', '클래스 33위. 선두와 2.9초 차.'),
    ('race', '현재 33위. 선두와 차이 0.9초.'): ('Charon', '클래스 33위. 선두와 0.9초 차.'),
    ('spotter', '클래스 51위로 올라섰습니다.'): ('Fenrir', '순위 올랐습니다. 클래스 51위입니다.'),
    ('spotter', '순위 올랐습니다. 클래스 8위입니다.'): ('Fenrir', '클래스 8위로 올라섰습니다.'),
    ('spotter', '클래스 52위로 내려갔습니다.'): ('Fenrir', '순위 내려갔습니다. 클래스 52위입니다.'),
    ('coach', '다음 15번 코너. 지난 랩은 제동이 일렀습니다. 0.6초 잃었습니다.'): ('Algenib', '다음 15번 코너. 지난 랩에 0.6초 잃었습니다. 제동이 일렀습니다.'),
    ('coach', '다음 4번 코너. 지난 랩은 가속이 늦었습니다. 0.7초 잃었습니다.'): ('Algenib', '다음 4번 코너. 지난 랩에 0.7초 잃었습니다. 가속이 늦었습니다.'),
    ('coach', '다음 12번 코너. 지난 랩에 0.9초 잃었습니다.'): ('Algenib', '다음 12번 코너. 지난 랩 손실 구간입니다. 0.9초 잃었습니다.'),
}


def replacement(role, text, packs=None):
    entry = RECOVERIES.get((role, text))
    if entry is None:
        return text
    if packs is not None and packs.has_selection(role):
        if packs.has(role, text) or not packs.is_builtin(packs.selections.get(role)):
            return text
    from race_engineer import role_voice
    return entry[1] if role_voice(role) == 'ko-KR-Chirp3-HD-' + entry[0] else text


def recovered_event(event, packs):
    if not event:
        return event
    role = event.get('engineer')
    original = event.get('speech_parts') or [event.get('speech_text')]
    selected = [replacement(role, text, packs) for text in original]
    if selected == original:
        return event
    spoken = ' '.join(selected)
    result = {**event, 'speech_text': spoken, 'spoken_text': spoken, 'prepared_only': True}
    if event.get('speech_parts'):
        result['speech_parts'] = selected
    if event.get('text') == event.get('speech_text'):
        result['text'] = spoken
    if 'speech_required_s' in result:
        from radio_policy import speech_seconds
        result['speech_required_s'] = max(result['speech_required_s'], round(speech_seconds(spoken) + .5, 3))
    return result
