"""Second pack of wordings: more ways to say the calls that come up most often.

Pure data. Each table that owns the first wordings appends these to its own:
spotter.VARIANTS, race_radio.STATIC_CALLS, radio_audio.VARIANTS and
radio_phrases.PHRASES. The first wording of every call is never changed (tests and
cached audio depend on it), so removing this pack only makes the radio repeat itself
sooner.

The same rules as the first pack (decided by ear): whole sentences, no commas except
"박스, 박스.", a number is never followed by a comma, polite speech, and nothing that
was not measured. Side-by-side calls stay as short as the originals.
"""

# Side-by-side calls (spotter.VARIANTS).
SPOTTER = {
    'left': ('왼쪽입니다.', '왼쪽에 차 있습니다.', '왼쪽 붙었습니다.', '차량 왼쪽.'),
    'right': ('오른쪽입니다.', '오른쪽에 차 있습니다.', '오른쪽 붙었습니다.', '차량 오른쪽.'),
    'both': ('양쪽입니다. 라인 유지.', '좌우 모두 있습니다.', '양쪽에 차 있습니다. 그대로 가세요.'),
    'two_left': ('왼쪽에 두 대입니다.', '왼쪽 두 대 있습니다.'),
    'two_right': ('오른쪽에 두 대입니다.', '오른쪽 두 대 있습니다.'),
    'left_only': ('이제 왼쪽만 있습니다.', '오른쪽은 비었습니다. 왼쪽 남았습니다.'),
    'right_only': ('이제 오른쪽만 있습니다.', '왼쪽은 비었습니다. 오른쪽 남았습니다.'),
    'left_one': ('왼쪽 한 대 남았습니다.', '왼쪽 이제 한 대입니다.'),
    'right_one': ('오른쪽 한 대 남았습니다.', '오른쪽 이제 한 대입니다.'),
    'clear_left': ('왼쪽 없습니다.', '왼쪽 빠졌습니다.', '왼쪽 깨끗합니다.'),
    'clear_right': ('오른쪽 없습니다.', '오른쪽 빠졌습니다.', '오른쪽 깨끗합니다.'),
    'clear_all': ('모두 클리어.', '양쪽 없습니다.', '좌우 비었습니다.', '클리어.'),
    'hold': ('아직 옆에 있습니다.', '옆에 그대로 있습니다. 라인 유지.'),
    'hold_left': ('아직 왼쪽입니다.', '왼쪽 그대로 있습니다.', '왼쪽 계속 있습니다.'),
    'hold_right': ('아직 오른쪽입니다.', '오른쪽 그대로 있습니다.', '오른쪽 계속 있습니다.'),
    'hold_both': ('아직 양쪽입니다.', '양쪽 그대로 있습니다.'),
    'hold_two_left': ('왼쪽 두 대 그대로입니다.', '아직 왼쪽 두 대입니다.'),
    'hold_two_right': ('오른쪽 두 대 그대로입니다.', '아직 오른쪽 두 대입니다.'),
}

# Flags, traffic, pit lane and car warnings (race_radio.STATIC_CALLS).
STATIC = {
    'traffic_faster_behind': ('뒤에서 빠른 클래스가 옵니다.', '빠른 클래스가 뒤에서 접근합니다.', '뒤쪽에 빠른 클래스 차량입니다.'),
    'traffic_slower_ahead': ('앞에 느린 클래스 차량입니다.', '느린 클래스를 따라잡고 있습니다.', '앞쪽 느린 클래스에 붙고 있습니다.'),
    'traffic_lapping_behind': ('뒤에서 한 랩 앞선 차량이 옵니다.', '랩을 앞선 차량이 뒤에서 접근합니다.'),
    'traffic_lapped_ahead': ('앞에 한 랩 뒤진 차량입니다.', '랩이 뒤진 차량을 따라잡고 있습니다.'),
    'hazard_off_ahead': ('앞쪽에 코스를 벗어난 차가 있습니다.', '전방 코스 이탈 차량입니다.', '앞에 트랙 밖 차량. 조심하세요.'),
    'hazard_slow_ahead': ('앞쪽에 아주 느린 차가 있습니다.', '전방에 느린 차량입니다. 조심하세요.', '앞에 느린 차. 주의하세요.'),
    'close_behind': ('뒤차가 붙었습니다.', '바로 뒤에 있습니다.', '뒤에 바짝 붙어 있습니다.'),
    'green': ('그린입니다.', '그린 플래그 나왔습니다.'),
    'yellow': ('옐로입니다. 전방 주의하세요.', '옐로 플래그 나왔습니다.', '옐로. 앞쪽 조심하세요.'),
    'caution': ('풀코스 옐로입니다. 게임 지시를 확인하세요.',),
    'blue': ('블루 플래그 나왔습니다. 뒤를 확인하세요.', '블루 플래그. 뒤에 빠른 차가 있습니다.'),
    'debris': ('데브리입니다. 노면 조심하세요.', '노면에 파편이 있습니다. 주의하세요.', '데브리 플래그 나왔습니다.'),
    'white': ('화이트 플래그 나왔습니다.',),
    'finish': ('체커드 플래그 나왔습니다.',),
    'pit_enter': ('피트로드입니다. 제한속도 지키세요.', '피트 진입했습니다. 속도 확인하세요.'),
    'pit_exit': ('피트 나왔습니다. 합류 차량 조심하세요.', '피트 출구 지났습니다. 주변 확인하세요.'),
    'pit_speed': ('피트 속도 초과입니다. 줄이세요.', '너무 빠릅니다. 피트 제한속도 지키세요.'),
    'service_start': ('작업 들어갑니다.', '피트 작업 중입니다.'),
    'service_done': ('작업 완료입니다. 나가면서 출구 확인하세요.', '다 됐습니다. 출구 차량 확인하세요.'),
    'optional_repair': ('선택 수리 신호가 켜졌습니다.',),
    'mandatory_repair': ('필수 수리 신호가 켜졌습니다.',),
    'fuel_low': ('연료가 거의 없습니다.',),
}
# Distance to the pit stall: two more shapes for every distance.
PIT_BOX = ('피트박스까지 {distance}미터입니다.', '{distance}미터 앞 피트박스.')

# Fixed engineer calls (radio_audio.VARIANTS).
CALLS = {
    'approach': ('뒤차 최근 랩이 더 빠릅니다.', '같은 클래스 뒤차가 페이스가 좋습니다.'),
    'pit_ahead': ('앞차 피트 들어갔습니다.',),
    'pit_behind': ('뒤차 피트 들어갔습니다.',),
    'class_traffic_ahead': ('앞쪽에 다른 클래스입니다.', '앞에 다른 클래스 차가 있습니다.'),
    'class_traffic_behind': ('뒤쪽에 다른 클래스입니다.', '뒤에 다른 클래스 차가 있습니다.'),
    'fuel_critical': ('연료가 바닥입니다. 이번 랩에 들어오세요.', '이번 랩 피트입니다. 연료가 한 랩분입니다.'),
    'incident': ('인시던트가 추가됐습니다.', '인시던트 점수 늘었습니다.'),
    'incident_coaching': ('인시던트가 이어지고 있습니다. 한 랩은 쉬어 가세요.',),
    'coach_understeer': ('이 구간에서 앞이 밀린다고 여러 번 말씀하셨습니다. 진입 속도를 조금 낮춰 보세요.',),
    'coach_understeer_entry': ('이 구간 진입에서 앞이 밀린다고 여러 번 말씀하셨습니다. 브레이크를 조금 더 길게 가져가 보세요.',),
    'coach_understeer_exit': ('이 구간 탈출에서 앞이 밀린다고 여러 번 말씀하셨습니다. 가속을 조금 기다렸다 시작해 보세요.',),
    'coach_oversteer': ('이 구간에서 뒤가 불안하다고 여러 번 말씀하셨습니다. 핸들을 조금 더 부드럽게 돌려 보세요.',),
    'coach_oversteer_entry': ('이 구간 진입에서 뒤가 불안하다고 여러 번 말씀하셨습니다. 브레이크를 조금 더 부드럽게 풀어 보세요.',),
    'coach_oversteer_exit': ('이 구간 탈출에서 뒤가 불안하다고 여러 번 말씀하셨습니다. 가속 페달을 조금 더 천천히 열어 보세요.',),
    'coach_braking': ('이 구간에서 제동이 불안하다고 여러 번 말씀하셨습니다. 제동을 조금 일찍 시작해 보세요.',),
}

# Sentences with numbers (radio_phrases.PHRASES). Every wording here is prepared for the whole range of its numbers.
PHRASES = {
    'lap_time_read': ('방금 랩 {lap}입니다.', '{lap} 나왔습니다.', '랩타임은 {lap}입니다.'),
    'position_up': ('클래스 {pos}까지 올라왔습니다.',),
    'position_down': ('클래스 {pos}로 밀렸습니다.',),
    'position_now': ('지금 클래스 {pos}입니다.', '순위는 클래스 {pos}입니다.'),
    'gap_ahead_closing': ('앞차와 {gap} 차. 좁혀지고 있습니다.',),
    'gap_behind_closing': ('뒤차와 {gap} 차. 좁혀지고 있습니다.',),
    'brief_gap_ahead': ('앞차와 간격은 {gap}입니다.',),
    'brief_gap_behind': ('뒤차와 간격은 {gap}입니다.',),
    'pace_slower_by': ('방금 랩은 평소보다 {loss} 느렸습니다.',),
    'pace_faster_by': ('방금 랩은 평소보다 {loss} 빨랐습니다.',),
    'time_left': ('이제 {min} 남았습니다.',),
    'pit_two': ('두 랩 뒤에 피트합니다.', '피트 두 랩 전입니다.'),
    'pit_fuel_add': ('{liters} 넣습니다.',),
    'last_lap': ('마지막 랩입니다. 집중합시다.', '이제 마지막 랩입니다.'),
    'tyre_keep': ('타이어 교체 없이 갑니다.', '타이어는 이번에 안 바꿉니다.'),
    'tyre_change': ('타이어도 새것으로 갑니다.', '이번에 타이어 바꿉니다.'),
    'corner_call_brake_early': ('{turn} 다가옵니다. 지난 랩에 {loss} 잃었습니다. 제동이 일렀습니다.',),
    'corner_call_min_speed': ('{turn} 다가옵니다. 지난 랩에 {loss} 잃었습니다. 코너 속도가 낮았습니다.',),
    'corner_call_throttle_late': ('{turn} 다가옵니다. 지난 랩에 {loss} 잃었습니다. 가속이 늦었습니다.',),
    'corner_call_time': ('{turn} 다가옵니다. 지난 랩에 {loss} 잃었습니다.',),
    'corner_focus_brake_early': ('곧 다음 코너입니다. 지난 랩에 {loss} 잃었습니다. 제동이 일렀습니다.',),
    'corner_focus_min_speed': ('곧 다음 코너입니다. 지난 랩에 {loss} 잃었습니다. 코너 속도가 낮았습니다.',),
    'corner_focus_throttle_late': ('곧 다음 코너입니다. 지난 랩에 {loss} 잃었습니다. 가속이 늦었습니다.',),
    'corner_focus_time': ('곧 다음 코너입니다. 지난 랩에 {loss} 잃었습니다.',),
}

# The formation lap, from the eleventh time at a track on: said the way one talks to someone, not as a statement
# ("이 트랙 잘 알죠?", not "이 트랙은 잘 아는 곳입니다.": the driver's choice). A hundred of them, in several tones
# (asking what he already knows, glad to be back, building him up, a little humour, a nudge, calm).
# A mark in square brackets is a pause for the voice.
FAMILIAR = (
    # asking what he already knows
    '이 트랙 잘 알죠?',
    '여기는 잘 아시죠?',
    '이 트랙은 이제 훤하죠?',
    '여기 어떻게 달리는지 다 아시죠?',
    '이 트랙은 설명 안 해도 되죠?',
    '여기 제동 지점은 다 기억하시죠?',
    '이 트랙은 이제 눈 감고도 그려지죠?',
    '여기는 따로 말씀 안 드려도 되겠죠?',
    '이 트랙 리듬은 몸이 기억하죠?',
    '여기는 이제 길이 다 보이시죠?',
    '이 트랙은 손에 익었죠?',
    '여기 어디가 까다로운지는 이미 아시죠?',
    '이 트랙은 이제 편하시죠?',
    '여기서는 뭘 해야 할지 아시죠?',
    '이 트랙은 이제 식은 죽 먹기죠?',
    '여기는 브리핑이 필요 없죠?',
    '이 트랙은 숙제 다 해 오셨죠?',
    '여기 첫 코너는 이제 익숙하죠?',
    '이 트랙은 자신 있죠?',
    '여기는 제가 더 설명할 게 없죠?',
    # glad to be back
    '여기 또 왔네요.',
    '또 이 트랙이네요. 반갑죠?',
    '다시 왔습니다. 여기 좋아하시잖아요.',
    '오늘도 여기네요. 이제 단골이시죠?',
    '익숙한 곳에 또 왔네요.',
    '또 만났네요. 이 트랙이랑은 오랜 사이잖아요.',
    '다시 여기네요. 고향에 온 것 같죠?',
    '오늘도 이 트랙이에요. 마음 편하시죠?',
    '여기 또 오셨네요. 이제 집 같죠?',
    '익숙한 풍경이죠? 다시 돌아왔습니다.',
    '또 여기예요. [pause short] 이제 인사도 필요 없는 사이죠?',
    '늘 오던 데 또 왔네요.',
    '다시 이 길이네요. 발걸음 가볍죠?',
    '오늘도 단골 트랙이네요.',
    '여기 오랜만은 아니죠? 또 왔습니다.',
    '또 이곳이네요. 정들었죠?',
    '이 트랙에 다시 섰네요. 느낌 좋죠?',
    '다시 왔어요. 여기는 늘 반갑네요.',
    '오늘도 익숙한 길 달리네요.',
    '여기 다시 보니까 좋죠?',
    # building him up
    '여기는 자신 있게 가도 되는 거 아시죠?',
    '이 트랙은 우리 편이잖아요.',
    '여기서는 망설일 거 없잖아요.',
    '이 트랙은 이미 다 풀어 본 문제잖아요.',
    '여기는 평소 하던 대로만 하면 되는 거 아시죠?',
    '이 트랙은 달린 만큼 쌓인 게 있잖아요.',
    '여기는 경험이 무기인 거 아시죠?',
    '이 트랙은 이제 우리 무대잖아요.',
    '여기는 답을 아는 트랙이잖아요.',
    '이 트랙에서는 겁날 게 없잖아요.',
    '여기는 믿고 달려도 되잖아요.',
    '이 트랙은 그동안 쌓은 랩이 있잖아요.',
    '여기는 리듬만 타면 되는 거 아시죠?',
    '이 트랙은 이제 다룰 줄 아시잖아요.',
    '여기는 하던 대로가 제일 빠른 거 아시죠?',
    '이 트랙은 손바닥 보듯 아시잖아요.',
    '여기서는 정말 많이 달려 보셨잖아요.',
    '이 트랙은 흐름이 몸에 붙었잖아요.',
    '여기는 실력 그대로 나오는 트랙이잖아요.',
    '이 트랙은 이제 믿는 구석이잖아요.',
    # a little humour
    '여기는 눈 감고도 달리시겠죠? [pause short] 그래도 눈은 뜨고 가세요.',
    '이 트랙은 이제 출근길 같죠?',
    '여기는 내비게이션 꺼도 되죠?',
    '이 트랙은 연석이랑도 인사하는 사이죠?',
    '여기는 하도 와서 주소 옮겨도 되겠어요.',
    '이 트랙은 이제 동네 한 바퀴죠?',
    '여기는 단골이라 자리도 정해져 있겠어요.',
    '이 트랙 지겹지도 않으세요? 또 왔네요.',
    '여기는 트랙이 먼저 알아보겠어요.',
    '이 트랙은 이제 산책로죠? [pause short] 조금 빠른 산책이요.',
    '여기는 이제 지도도 그리시겠어요.',
    '이 트랙은 꿈에서도 달리시죠?',
    '여기는 집보다 자주 오시는 거 아니에요?',
    '이 트랙은 연석이 이름 부르겠어요.',
    '여기 타이어 자국 중에 우리 것도 많겠죠?',
    '이 트랙은 이제 우리 동네죠?',
    '여기는 제가 설명하면 잔소리죠?',
    '이 트랙은 명예 주민 하셔도 되겠어요.',
    '여기는 길 잃고 싶어도 못 잃으시죠?',
    '이 트랙은 단골 할인 받아야겠어요.',
    # a nudge
    '여기 잘 아시잖아요. [pause short] 오늘은 지난번보다 조금만 더 가 볼까요?',
    '익숙한 트랙이죠? 익숙함에 속지만 맙시다.',
    '이 트랙 잘 아시니까 오늘은 더 깔끔하게 가 볼까요?',
    '여기는 아는 길이잖아요. 아는 만큼만 정확하게 가 봅시다.',
    '이 트랙 익숙하시죠? 오늘은 하나만 더 다듬어 볼까요?',
    '여기 수없이 달렸잖아요. [pause short] 오늘은 제일 좋은 버전 꺼내 볼까요?',
    '익숙한 곳일수록 기본이 중요한 거 아시죠?',
    '이 트랙은 실수하는 데도 아시잖아요. 오늘은 그것만 빼 볼까요?',
    '여기 익숙하다고 방심하지는 않으실 거죠?',
    '이 트랙에서 좋은 랩 많이 만드셨잖아요. 오늘도 하나 더 만들어 볼까요?',
    # calm
    '여기는 익숙하니까 서두를 거 없어요.',
    '이 트랙 잘 아시니까 차분하게 시작해요.',
    '여기는 편한 곳이잖아요. 호흡부터 고르고 가요.',
    '이 트랙은 익숙하니까 첫 랩은 하던 대로 가요.',
    '여기는 아는 곳이니까 리듬부터 찾아요.',
    '이 트랙은 익숙하니까 타이어 올라올 때까지만 기다려요.',
    '여기 잘 아시니까 오늘도 차근차근 가요.',
    '이 트랙은 낯설 게 없잖아요. 평소처럼 풀어 가요.',
    '여기는 익숙한 길이니까 긴장 내려놓으셔도 돼요.',
    '이 트랙은 늘 달리던 곳이잖아요. 오늘도 평소대로 가요.',
)


# Third pack (2026-10-16): more wordings for the calls heard most often, so long races repeat less.
# Kept apart so the listening page can play only these; merged below after the second pack, so every
# existing 'key#n' keeps its wording and clips already fetched stay in use. Same rules as above:
# no commas, a number ends its sentence or runs on naturally, corner calls say what was measured.
SPOTTER_MORE = {
    'left': ('왼쪽 차량 있습니다.', '왼쪽 조심하세요.'),
    'right': ('오른쪽 차량 있습니다.', '오른쪽 조심하세요.'),
    'both': ('양옆에 차 있습니다.', '양쪽 다 있습니다. 라인 지키세요.'),
    'two_left': ('왼쪽에 차 두 대.', '왼쪽 두 대 붙었습니다.'),
    'two_right': ('오른쪽에 차 두 대.', '오른쪽 두 대 붙었습니다.'),
    'left_only': ('왼쪽에만 남았습니다.', '오른쪽 빠졌습니다. 왼쪽은 있습니다.'),
    'right_only': ('오른쪽에만 남았습니다.', '왼쪽 빠졌습니다. 오른쪽은 있습니다.'),
    'left_one': ('왼쪽에 한 대 남았습니다.', '한 대 빠졌습니다. 왼쪽 한 대 남았습니다.'),
    'right_one': ('오른쪽에 한 대 남았습니다.', '한 대 빠졌습니다. 오른쪽 한 대 남았습니다.'),
    'clear_left': ('왼쪽 이제 없습니다.', '왼쪽 정리됐습니다.'),
    'clear_right': ('오른쪽 이제 없습니다.', '오른쪽 정리됐습니다.'),
    'clear_all': ('주변 비었습니다.', '이제 옆에 아무도 없습니다.'),
    'hold': ('옆에 아직 있습니다.', '여전히 옆에 있습니다.'),
    'hold_left': ('왼쪽 아직 있습니다.', '여전히 왼쪽입니다.'),
    'hold_right': ('오른쪽 아직 있습니다.', '여전히 오른쪽입니다.'),
    'hold_both': ('양쪽 아직 있습니다.', '여전히 양쪽입니다.'),
    'hold_two_left': ('왼쪽 두 대 아직 있습니다.',),
    'hold_two_right': ('오른쪽 두 대 아직 있습니다.',),
}

STATIC_MORE = {
    'traffic_faster_behind': ('빠른 클래스가 뒤에 붙고 있습니다.', '뒤에 빠른 클래스 옵니다. 라인 지키세요.'),
    'traffic_slower_ahead': ('느린 클래스 차량이 앞에 있습니다.', '앞쪽에 느린 클래스입니다. 추월 준비하세요.'),
    'traffic_lapping_behind': ('한 랩 앞선 차가 뒤에 옵니다.', '뒤에 랩을 앞선 차량입니다. 라인 지키세요.'),
    'traffic_lapped_ahead': ('한 랩 뒤진 차가 앞에 있습니다.', '앞쪽에 랩이 뒤진 차량입니다.'),
    'hazard_off_ahead': ('전방에 코스 밖으로 나간 차가 있습니다.',),
    'hazard_slow_ahead': ('전방 차량이 많이 느립니다. 조심하세요.',),
    'close_behind': ('뒤차 바짝 붙었습니다.', '바로 뒤에 차 있습니다.'),
    'green': ('그린 나왔습니다.', '그린 플래그. 가세요.'),
    'yellow': ('옐로 플래그. 조심하세요.',),
    'caution': ('풀코스 옐로 나왔습니다. 게임 지시를 따르세요.',),
    'red': ('레드 플래그 나왔습니다. 게임 지시를 확인하세요.',),
    # Use the already recorded neutral warnings. A blue flag alone does not
    # establish a safe place to change line or instruct an immediate yield.
    'blue': (),
    'debris': ('데브리 플래그. 노면에 파편 있습니다.',),
    'white': ('화이트 플래그. 마지막 랩입니다.',),
    'finish': ('체커드 플래그. 수고하셨습니다.',),
    'pit_enter': ('피트로드 들어왔습니다. 제한속도 확인하세요.',),
    'pit_exit': ('피트 출구입니다. 트랙 합류 조심하세요.',),
    'pit_speed': ('피트 속도가 너무 빠릅니다. 줄이세요.',),
    'service_done': ('작업 끝났습니다. 출구 확인하세요.',),
    'fuel_low': ('연료가 바닥나고 있습니다.',),
    'mandatory_repair': ('필수 수리 신호입니다.',),
    'optional_repair': ('선택 수리 신호입니다.',),
    'ten_laps': ('열 랩 남았습니다. 집중합시다.',),
    'five_laps': ('다섯 랩 남았습니다. 끝까지 집중합시다.',),
}

CALLS_MORE = {
    'approach': ('뒤차 페이스가 좋습니다. 거울 보세요.',),
    'class_traffic_ahead': ('앞쪽에 다른 클래스 차량입니다.',),
    'class_traffic_behind': ('뒤쪽에 다른 클래스 차량입니다.',),
    'pace_faster': ('방금 랩 좋았습니다. 최근보다 빨랐습니다.',),
    'pace_slower': ('방금 랩은 조금 느렸습니다.',),
    'incident': ('인시던트 점수가 추가됐습니다.',),
    'personal_best': ('세션 베스트 나왔습니다.',),
    'position': ('순위가 바뀌었습니다.',),
    'corner_brake_early': ('다음 코너입니다. 지난 랩은 제동이 일렀습니다.',),
    'corner_min_speed': ('다음 코너입니다. 지난 랩은 코너 속도가 낮았습니다.',),
    'corner_throttle_late': ('다음 코너입니다. 지난 랩은 가속이 늦었습니다.',),
    'corner_time': ('다음 코너입니다. 지난 랩에 시간을 잃었습니다.',),
}

PHRASES_MORE = {
    'gap_ahead_closing': ('앞차와 간격 {gap}. 줄어들고 있습니다.', '앞차 {gap}. 계속 따라붙고 있습니다.'),
    'gap_behind_closing': ('뒤차 {gap}. 따라오고 있습니다.', '뒤차와 간격 {gap}. 좁혀지고 있습니다.'),
    'brief_gap_ahead': ('앞차와는 {gap} 차.', '지금 앞차까지 {gap}입니다.'),
    'brief_gap_behind': ('뒤차와는 {gap} 차.', '지금 뒤차까지 {gap}입니다.'),
    'position_up': ('순위 올랐습니다. 지금 클래스 {pos}입니다.', '좋습니다. 클래스 {pos}로 올라왔습니다.'),
    'position_down': ('순위 내려갔습니다. 지금 클래스 {pos}입니다.', '클래스 {pos}로 내려왔습니다.'),
    'position_now': ('지금 순위는 클래스 {pos}입니다.',),
    'pace_slower_by': ('최근보다 {loss} 느린 랩입니다.', '방금 랩은 {loss} 느렸습니다.'),
    'pace_faster_by': ('최근보다 {loss} 빠른 랩입니다. 좋습니다.', '방금 랩은 {loss} 빨랐습니다.'),
    'time_left': ('앞으로 {min} 남았습니다.', '경기 시간 {min} 남았습니다.'),
    'laps_left': ('앞으로 {laps} 남았습니다.', '남은 랩은 {laps}입니다.'),
    'laps_to_go': ('앞으로 {laps} 남았습니다.', '이제 {laps} 남았습니다.'),
    'pit_fuel_add': ('이번에는 {liters} 넣습니다.',),
    'halfway': ('경기 반 왔습니다. 클래스 {pos}.', '절반 지점입니다. 지금 클래스 {pos}.'),
    'delta_ahead': ('이번 랩 베스트보다 {loss} 앞서 있습니다.', '지금 페이스 좋습니다. 베스트보다 {loss} 빠릅니다.'),
    'delta_behind': ('이번 랩 베스트보다 {loss} 뒤져 있습니다.', '지금은 베스트보다 {loss} 느립니다.'),
    'catch_rate': ('앞차와 랩마다 {loss}씩 좁히고 있습니다.',),
    'lose_rate': ('뒤차가 랩마다 {loss}씩 따라오고 있습니다.',),
    'corner_focus_brake_early': ('곧 코너입니다. 지난 랩은 제동이 일렀습니다. {loss} 잃었습니다.',),
    'corner_focus_min_speed': ('곧 코너입니다. 지난 랩은 코너 속도가 낮았습니다. {loss} 잃었습니다.',),
    'corner_focus_throttle_late': ('곧 코너입니다. 지난 랩은 가속이 늦었습니다. {loss} 잃었습니다.',),
    'corner_focus_time': ('곧 코너입니다. 지난 랩에 {loss} 잃었습니다.',),
    'corner_call_brake_early': ('곧 {turn}입니다. 지난 랩은 제동이 일렀습니다. {loss} 잃었습니다.',),
    'corner_call_min_speed': ('곧 {turn}입니다. 지난 랩은 코너 속도가 낮았습니다. {loss} 잃었습니다.',),
    'corner_call_throttle_late': ('곧 {turn}입니다. 지난 랩은 가속이 늦었습니다. {loss} 잃었습니다.',),
    'corner_call_time': ('곧 {turn}입니다. 지난 랩에 {loss} 잃었습니다.',),
    'race_result': ('체커입니다. 클래스 {pos}로 마쳤습니다. 수고하셨습니다.', '경기 끝났습니다. 클래스 {pos}입니다. 잘하셨습니다.'),
    'fuel_short_by': ('끝까지 가려면 {short} 더 필요합니다.',),
    'incident_limit': ('인시던트 {points}입니다. 한도까지 {left} 남았습니다.',),
    'brief_corner_loss': ('지난 랩 {turn}에서 {loss} 잃었습니다.',),
    'brief_corner_also': ('{turn}에서도 {loss} 손해 봤습니다.',),
}

for _table, _more in ((SPOTTER, SPOTTER_MORE), (STATIC, STATIC_MORE), (CALLS, CALLS_MORE), (PHRASES, PHRASES_MORE)):
    for _key, _texts in _more.items():
        _table[_key] = tuple(_table.get(_key, ())) + tuple(_texts)
