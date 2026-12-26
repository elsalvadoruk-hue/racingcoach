"""Synthesize every engineer wording and number sentence into the app's audio cache.

The same job as the screen's "전부 받아 두기" button, runnable without the app.
Sends real, billed Google TTS requests (about 17,400 short sentences on a
first run). Already cached clips are skipped, so it can be stopped with
Ctrl+C and started again.

    python scripts/prepare_radio_audio.py            # fetch what is missing
    python scripts/prepare_radio_audio.py --status   # count only, no requests
    python scripts/prepare_radio_audio.py --long-lap observed --status  # 10/11 minute heads only
    python scripts/prepare_radio_audio.py --long-lap full --status      # 3 heads + 100 short endings
    For --long-lap, omitting --status requests billed TTS and recognition
    for missing pieces of the current IRACING_TTS_SPOTTER_VOICE only.
    Rejected takes are listed at the end (exit 1). Rerun to retry only gaps.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "iRacing_Backend"))


def cache_directory() -> Path:
    # The folder the app uses: next to the voice note database unless overridden.
    import app_settings
    database = os.getenv("IRACING_VOICE_DB_PATH", "").strip()
    folder = Path(database).expanduser().parent if database else app_settings.data_dir()
    return Path(os.getenv("IRACING_RADIO_AUDIO_DIR") or folder / "radio_audio")


def prepare_long_lap(directory, scope, status):
    """An opt-in subset, independent of the normal bulk queue and readiness scan."""
    from lap_radio_audio import decode_piece, stamp
    from number_splice import Pieces, UnverifiedPiece, long_lap_pieces
    from radio_phrases import SPOTTER_VOICES, VOICE_PREFIX
    from race_engineer import role_voice

    voice = role_voice('spotter')
    if voice not in {VOICE_PREFIX + name for name in SPOTTER_VOICES}:
        raise ValueError('기본 스포터 목소리를 선택하세요.')
    store = Pieces(None, directory / 'pieces')
    pieces = long_lap_pieces(scope)
    print(f'장거리 랩타임 추가 조각 · {voice} · {store.directory}')

    def check(path):
        before = stamp(path)
        if before[0] > 16 * 1024 * 1024:
            raise ValueError('음성 조각 크기를 확인하세요.')
        samples = decode_piece(path.read_bytes(), path.suffix)
        if not samples.any() or stamp(path) != before:
            raise ValueError('음성 조각을 확인하세요.')

    missing = []
    for piece in pieces:
        path = store.path('spotter', piece.key, voice=voice)
        stored = store.stored(path)
        if stored is None:
            missing.append(piece)
            print(f'누락 · {piece.says} · {path.name}')
        else:
            check(stored)
    print(f'추가 조각 {len(pieces)}개 중 누락 {len(missing)}개')
    if status or not missing:
        return 0

    import app_settings
    from voice_coach import GoogleSpeech
    app_settings.apply_environment()
    store.speech = GoogleSpeech()
    if not os.getenv('GCP_PROJECT_ID', '').strip() or not store.speech.status()['recognition_installed']:
        raise ValueError('장거리 랩타임 준비에는 Google 프로젝트 ID와 음성 인식 패키지가 필요합니다.')
    failures = []
    for piece in missing:
        print(f'준비 중 · {piece.says}', flush=True)
        path = store.path('spotter', piece.key, voice=voice)
        try:
            store.piece('spotter', piece, voice=voice)
        except UnverifiedPiece as exc:
            failures.append((piece.says, path.name, str(exc)))
            continue
        check(store.stored(path))
    if failures:
        for wording, name, reason in failures:
            print(f'실패 · {wording} · {name} · {reason}')
        print(f'검증 실패 {len(failures)}개 · 같은 명령을 실행하면 누락된 조각만 다시 준비합니다.')
        return 1
    print('추가 조각 준비 완료 · 배포 전에 숫자와 연결 발음을 확인하세요.')
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--status", action="store_true", help="합성 요청 없이 준비 상태만 출력")
    parser.add_argument("--long-lap", choices=('observed', 'minutes', 'full'),
                        help="장거리 스포터 추가 조각만 준비합니다. 실누락 2개 / 분 3개 / 전체 103개")
    parser.add_argument("--roles", nargs="*", help="이 담당의 문장만 (예: spotter). 다른 스포터 목소리를 동시에 받을 때 엔지니어 문장을 겹쳐 받지 않게")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.long_lap:
        if args.roles is not None and args.roles != ['spotter']:
            parser.error('--long-lap은 스포터 전용입니다.')
        return prepare_long_lap(cache_directory(), args.long_lap, args.status)
    import app_settings
    app_settings.apply_environment()
    from radio_audio import RadioAudioCache
    from voice_coach import AudioPreparation, GoogleSpeech

    directory = cache_directory()
    job = AudioPreparation(RadioAudioCache(GoogleSpeech(), directory))
    if args.roles:
        job._items = [item for item in job.items() if item[0] in args.roles]
    status = job.status()
    print(f"저장 위치: {directory}")
    print(f"준비됨 {status['ready']} / {status['total']} · 남은 {status['missing']}개, 약 {status['characters_missing']}자", flush=True)
    if args.status or not status["missing"]:
        return 0
    started = time.monotonic()
    job.start()
    try:
        while job.running():
            time.sleep(30)
            status = job.status()
            print(f"[{(time.monotonic() - started) / 60:5.1f}분] {status['ready']} / {status['total']} · 실패 {status['failed']}", flush=True)
    except KeyboardInterrupt:
        job.stop()
        job.join(30)
    job._ready = (0., None)
    status = job.status()
    print(f"끝: {status['state']} · 준비됨 {status['ready']} / {status['total']} · 실패 {status['failed']} {status['message']}", flush=True)
    return 0 if status["state"] == "COMPLETE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
