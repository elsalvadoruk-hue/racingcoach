"""Make a copy of the app that can be handed to someone else: one folder, nothing personal in it.

The copy holds the program, the built screen and a data/ folder with the voice clips
already fetched, the confirmed corner numbers and the measured pit facts. It does not
hold the analysis database, voice notes, telemetry, Garage61 laps, the Google key,
the Garage61 token, logs or backups. Whoever receives it enters their own folders,
key and token on the screen (Settings tab); those land in the copy's own data/ folder.

    python scripts/make_share_copy.py                       # writes to share/iracing-coach
    python scripts/make_share_copy.py --out E:\\coach-share
    python scripts/make_share_copy.py --no-audio            # exclude downloaded caches; keep built-in fallback clips
    python scripts/make_share_copy.py --out share/iracing-coach-1.2.0 --zip   # also the full installer zip beside it

Nothing is sent anywhere and this installation is not changed.
"""
from __future__ import annotations

import argparse
import ast
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import sys
import tempfile
import zipfile

from audit_git import BUNDLED_RADIO, FALLBACK_FOLDER, forbidden_path, private_asset

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "iRacing_Backend"))
import app_settings  # noqa: E402

# Only what is listed here is copied; a new personal file can never slip in by default.
ROOT_FILES = ("실행.bat", "설치.bat", "LMU 슬립 테스트 시작.bat", "LMU 슬립 테스트 종료.bat", "패치 노트.txt", "README.md", "package.json", "package-lock.json", "jsconfig.json", "components.json",
              "tailwind.config.js", "postcss.config.js", ".gitignore", "log-upload-url.txt")
ROOT_FOLDERS = ("src", "public", "build", "manual")
BACKEND_SKIP = ("gcp-key.json", "garage61_api_token.txt")
SCRIPTS = ("launch_app.py", "install_ui.py", "serve_ui.py", "prepare_radio_audio.py", "test_launch_app.py", "make_share_copy.py", "make_patch.py", "read_coach_log.py", "read_timing_log.py",
           # 설치.bat and 실행.bat pick a supported Python through this.
           "find_python.bat", "audit_git.py",
           "review_short_radio.py", "short-radio-review.html", "open_short_radio_review.bat",
           # The web settings tab and the driving overlay run this window process.
           "tire_overlay.py", "overlay_sample.py", "overlay_trace.py", "overlay_celebration.py", "overlay_demo_data.py",
           "overlay_native.py", "overlay_theme.py", "overlay_rendering.py", "overlay_commands.py", "overlay_race_result.py", "overlay_studio_view.py", "overlay_preview.py", "overlay_slip.py", "overlay_slip_live.py",
           "overlay_slip_replay.py", "replay_slip_pipeline.py", "replay_slip_feedback.py",
           "capture_slip_source.py", "check_slip_capture.py", "import_slip_passes.py", "review_slip_pair.py", "lmu_slip_test.py",
           "enrich_ibt_offline.py", "diagnose_signals_offline.py")
REQUIRED_OVERLAY_SCRIPTS = ("overlay_sample.py", "overlay_trace.py", "overlay_celebration.py", "overlay_demo_data.py",
                            "overlay_native.py", "overlay_theme.py", "overlay_rendering.py", "overlay_commands.py", "overlay_race_result.py", "overlay_studio_view.py", "overlay_preview.py", "overlay_slip.py", "overlay_slip_live.py")
DATA_FILES = ("corner-definitions.json", "pit-knowledge.json")
TEXT_SUFFIXES = {".py", ".js", ".json", ".md", ".txt", ".bat", ".ps1", ".html", ".css", ".map", ".svg", ".yml", ".yaml", ".cfg", ".ini"}


def bundled_bridge_files(root: Path) -> list[str]:
    """Validate production bundles and list only their redistributable files."""
    backend = root / "iRacing_Backend"
    if not (backend / "lmu_shared_memory.py").is_file():
        return []
    lock = backend / 'lmu_lock'
    source = backend / 'lmu_lock.c'
    try:
        manifest = json.loads((lock / 'manifest.json').read_text(encoding='utf-8'))
        dll = (lock / 'lmu_lock.dll').read_bytes()
        pe = struct.unpack_from('<I', dll, 0x3c)[0]
        valid = (manifest.get('lock_version') == 1 and manifest.get('runtime') == 'STATIC_MSVC'
                 and manifest.get('source_sha256') == hashlib.sha256(source.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
                 and manifest.get('dll_sha256') == hashlib.sha256(dll).hexdigest()
                 and dll[:2] == b'MZ' and dll[pe:pe+4] == b'PE\0\0'
                 and struct.unpack_from('<H', dll, pe+4)[0] == 0x8664
                 and {p.name for p in lock.iterdir()} == {'manifest.json', 'lmu_lock.dll'})
        if not valid:
            raise ValueError('invalid lock manifest')
    except (OSError, ValueError, TypeError, AttributeError, struct.error) as exc:
        raise ValueError('LMU 잠금 DLL·소스·매니페스트 확인 실패') from exc
    from lmu_shared_memory import validate_bundled_bridges
    bundles = validate_bundled_bridges(backend / "lmu_bridges")
    if not bundles:
        raise ValueError("LMU 사전 빌드 브리지가 없습니다. 먼저 prepare_lmu_bridge.py를 실행하세요.")
    return [path.relative_to(root).as_posix() for path in (source, lock / 'lmu_lock.dll', lock / 'manifest.json')] + [path.relative_to(root).as_posix()
            for bundle in bundles
            for path in (bundle / "manifest.json", bundle / "lmu_native_bridge.dll")]


def retired_program_file(name: str) -> bool:
    path = name.replace('\\', '/').casefold()
    # Existing radio tests import the shared lap fixtures in this module.
    if path == 'iracing_backend/test_engineer_variation.py':
        return False
    return path in {
        'iracing_backend/requirements_engineer.txt', 'iracing_backend/test_corner_mark_button.py',
        'scripts/engineer_previews.py', 'scripts/drive_audit/engineer.py',
        'src/components/radiobuttonsettings.mark.test.jsx',
        'src/lib/radioonset.js', 'src/lib/radioonset.test.js', 'src/lib/radiousage.js', 'src/lib/radiousage.test.js',
        'manual/개인-엔지니어.md', 'manual/개인-무전-확장-기획.md',
    } or path.startswith(('iracing_backend/engineer_', 'iracing_backend/test_engineer_',
                          'src/components/engineer/', 'src/components/personalengineer.',
                          'src/usepersonalengineer.', 'src/lib/engineerplayer.', 'src/lib/engineerreview.'))


def exclude_program_file(name: str) -> bool:
    """Old installations can retain files after an in-place update.

    Apply the same exclusions to the share, built UI, app ZIP and manual patch.
    Published voice caches are selected separately by their manifest.
    """
    return retired_program_file(name) or (name not in BUNDLED_RADIO and forbidden_path(name))


def backend_files(root: Path) -> list[str]:
    """Plan the explicit backend files, including verified runtime resources."""
    bridges = bundled_bridge_files(root)
    backend = root / "iRacing_Backend"
    names = []
    for path in sorted(backend.iterdir()) if backend.is_dir() else []:
        if path.is_file() and path.name not in BACKEND_SKIP and (
                path.suffix == ".py" or path.name.startswith("requirements") or path.name in ("lmu_native_bridge.cpp", "sensevoice_model.json")):
            name = path.relative_to(root).as_posix()
            if not exclude_program_file(name):
                names.append(name)
    names += bridges + tire_reader_files(root)
    for name in names:
        validate_source_file(root / name, root)
    if (backend / 'live_damage.py').is_file():
        for name, sha in BUNDLED_RADIO.items():
            if name.startswith(FALLBACK_FOLDER):
                validate_source_file(root / name, root)
                if hashlib.sha256((root / name).read_bytes()).hexdigest() != sha:
                    raise ValueError(f'내장 안내 음원이 승인한 파일과 다릅니다: {name}')
                names.append(name)
    for name in names:
        validate_source_file(root / name, root)
    return names


def copy_backend(root: Path, out: Path) -> None:
    """Copy the preflighted program files without build logs or object files."""
    names = backend_files(root)
    for name in names:
        destination = out / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, destination)


def tire_reader_files(root: Path) -> list[str]:
    """Reviewed modules and thirteen pinned manual/dashboard reference images."""
    if not (root / 'iRacing_Backend/tire_overlay_control.py').is_file():
        return []
    package = root / 'iRacing_Backend/tire_reader'
    names = [f'{name}.py' for name in ('__init__', 'sdk', 'screen_reader', 'managed_overlay',
        'pressure_ocr', 'pressure_overlay', 'pressure_display', 'cockpit_gate', 'positions',
        'dash_locator', 'multi_dash_locator', 'vehicle_dash', 'window_visibility',
        'snapshot', 'lmu_source', 'advisor', 'coaching', 'performance', 'color_state', 'voice_audio', 'targets', 'history', 'log_export',
        'glyphs', 'digit_model', 'installed', 'pressure_advice', 'weather_panel', 'stint_wear',
        'pressure_floor', 'pressure_jump', 'recent_observations')]
    manifest = package / 'samples/gt3_dash/sources.json'
    listing = json.loads(manifest.read_text(encoding='utf-8'))
    if len(listing.get('vehicles', [])) != 13:
        raise ValueError('타이어 대시 기준 이미지 13개가 필요합니다.')
    names.append('samples/gt3_dash/sources.json')
    for row in listing['vehicles']:
        name = row['reference']
        if not re.fullmatch(r'[a-z0-9_]+\.(png|jpg)', name):
            raise ValueError('타이어 대시 기준 이미지 경로가 올바르지 않습니다.')
        path = package / 'samples/gt3_dash' / name
        if hashlib.sha256(path.read_bytes()).hexdigest() != row['image_sha256']:
            raise ValueError('타이어 대시 기준 이미지 해시가 다릅니다: ' + name)
        names.append('samples/gt3_dash/' + name)
    for name in names:
        if not (package / name).is_file():
            raise ValueError('타이어 오버레이 파일이 없습니다: ' + name)
    return [(package / name).relative_to(root).as_posix() for name in names]

FIRST_RUN = """iRacing 주행 코치 {version} - 처음 실행

그림이 들어간 설명서는 manual 폴더의 "매뉴얼.html"입니다. 더블클릭하면 브라우저로 열립니다.


■ 설치 (처음 한 번)

1. runtime\\python\\python.exe가 들어 있는 처음 설치용 ZIP은 별도 Python 설치가 필요 없습니다.
   소스나 공유본에 Python이 없다면 Python 3.10 이상을 설치합니다. 권장은 3.12입니다(3.13도 됩니다).
   python.org 에서 받고, 설치 첫 화면에서 "Add Python to PATH"를 꼭 체크하세요.
   Python 설치 관리자를 쓰고 있다면 명령 창에서 "py install 3.12"를 실행해도 됩니다.
   이미 깔린 Python이 있으면 그대로 두세요. 여러 개가 있으면 설치.bat이 3.12 → 3.13을 먼저 고릅니다.
2. 이 폴더를 원하는 곳에 둡니다. 한글이나 공백이 있는 경로도 괜찮습니다.
3. "설치.bat"을 더블클릭합니다. 필요한 패키지를 인터넷에서 받습니다. 몇 분 걸립니다.


■ 실행 (매번)

1. "실행.bat"을 더블클릭합니다.
2. 검은 창이 하나 뜨고 브라우저에 http://localhost:24157 이 열립니다.
   검은 창을 닫으면 프로그램이 꺼집니다.
3. 주행 중 음성을 들으려면 "음성 코치" 탭을 열고 "스포터 켜기"를 누릅니다.
   앱의 다른 화면으로 이동해도 음성은 유지됩니다. 앱 브라우저와 실행 창은 열어 두세요.


■ 아무 설정 없이 되는 것

- 주행 파일(IBT) 분석, 코너 비교, 셋업 A/B 실험
- 스포터: 좌우 차량, 깃발, 피트 안내
- 엔지니어 자동 안내: 랩타임, 연료, 피트, 타이어, 손상, 코너 코칭
  {audio_note}
  빠진 음성은 "설정 → 업데이트 → 빠진 음성 받기"로 받습니다.
  공개된 고정 음성 다운로드에는 Google 키와 합성 요금이 필요 없습니다.
  다운로드에는 인터넷이 필요하고, 준비된 고정 음성은 오프라인으로 재생합니다.

iRacing 기본 위치(문서\\iRacing\\telemetry)의 주행 파일은 자동으로 찾습니다.
다른 곳에 저장한다면 "설정" 탭에서 그 폴더를 추가하세요.


■ 음성 질문과 외부 서비스 준비

- 한국어 로컬 질문: "음성 코치 → 음성 인식"에서 "로컬 인식기 받기"를 누르고,
  단축키를 지정한 뒤 음성 인식을 켭니다. Google 키 없이 PC에서 인식합니다.
  이 기능은 개선용 로그 보내기 동의가 필요합니다. 인식 문장·답변·처리 결과가
  전송되며 원음은 전송하지 않습니다. "사용법·질문 예시"에서 지원 질문을 확인하세요.
- Google Cloud 키: Google 방식의 인식, AI 설명, 새 문장의 직접 음성 합성을 선택할 때 필요합니다.
  본인 Google Cloud 계정이 필요하고 사용한 만큼 본인에게 과금됩니다.
  만드는 방법은 "Google Cloud 서비스 계정 키 만들기"로 검색하세요.
  프로젝트에서 Speech-to-Text, Text-to-Speech, Vertex AI를 켜고
  서비스 계정의 JSON 키 파일을 받으면 됩니다.
  받은 파일은 "설정" 탭의 "키 파일 등록"으로 넣습니다.

- Garage61 토큰: 다른 드라이버의 기준 랩과 비교할 때만 필요합니다.
  만드는 방법은 "Garage61 API token"으로 검색하세요.
  받은 토큰은 "설정" 탭에 붙여 넣습니다.
  Garage61이 없어도 스포터와 엔지니어는 전부 동작하고, 분석은 내 랩끼리 비교합니다.


■ 알아 둘 것

- 모든 기록과 설정, 등록한 키와 토큰은 이 폴더의 data 폴더에 저장됩니다.
  백업하거나 다른 PC로 옮길 때는 이 폴더를 통째로 복사하면 됩니다.
- 이 폴더를 다시 남에게 줄 때는 통째로 주지 마세요. 내 기록과 키가 들어 있습니다.
  이 폴더에서 "python scripts\\make_share_copy.py"를 실행하면
  기록과 키를 뺀 공유본이 share 폴더에 만들어집니다.
- 브라우저 주소는 항상 http://localhost:24157 로 여세요.
  스포터 설정과 출력장치 선택이 이 주소의 브라우저에 저장됩니다.
- iRacing이나 Crew Chief의 스포터와 겹치지 않게 한 곳만 켜세요.
- 기본 분석·스포터는 게임 데이터를 읽습니다. iRacing에서 별도로 "피트 명령 보내기"를 켜면
  완성된 음성 피트 명령으로 급유·타이어·수리 예약을 보낼 수 있습니다.
  불완전한 명령의 수치·타이어 종류를 추측하지 않습니다. LMU 피트 명령 전송은 지원하지 않습니다.


■ 개선을 부탁할 때

주행 중 안내가 이상했다면 "설정" 탭의 "세션 로그 보내기"에서 그 주행의
"보내기"를 누르면 그 주행의 로그가 앱을 만든 사람에게 바로 전달됩니다.
"보내기" 버튼이 없으면 "로그 파일 받기"로 받은 zip 파일을 직접 보내 주세요.
원음, 주행 원본 파일, 키, 토큰, 폴더 경로는 들어가지 않고 드라이버 이름은 번호로 바뀝니다.
동의한 로컬 음성 질문의 인식 문장과 답변은 개선 로그에 포함됩니다.


■ 업데이트

"설정 → 업데이트 → 업데이트 받기 → 지금 다시 시작해서 적용"으로 갱신합니다.
기록과 설정은 유지됩니다. 최신 버전으로 바로 업데이트할 수 있습니다.
적용 후 "빠진 음성 받기"로 추가된 공개 음성을 받으세요.
지금 버전은 "설정" 탭 맨 위에 나오고, 버전마다 달라진 것은 "패치 노트.txt"에 있습니다.


■ 문제가 생기면

- 설치.bat에서 "Failed building wheel for PyYAML", "Microsoft Visual C++ 14.0 or greater is required":
  1.1.0 이하의 설치.bat에서 Python 3.15 같은 새 버전을 쓸 때 나던 오류입니다(1.2.0에서 고침). 최신 업데이트를 적용하고
  설치.bat을 다시 실행하세요. Visual C++을 설치할 필요는 없습니다.
- 설치.bat이 "Installation failed on Python 3.xx"와 "py install 3.12"를 안내함: 아주 새 Python에
  아직 준비되지 않은 패키지가 있는 것입니다. Python 3.12를 추가로 설치하고 설치.bat을 다시 실행하세요.
  다른 버전은 지우지 않아도 됩니다.
- 실행.bat이 바로 꺼짐: Python 설치와 "설치.bat" 실행 여부를 확인하세요.
- 주행 파일이 안 보임: iRacing에서 텔레메트리 기록을 켰는지, 차에서 내렸는지,
  "설정" 탭의 주행 파일 폴더에 실제 저장 위치가 있는지 확인하세요.
- 음성이 안 나옴: "빠진 음성 받기"를 완료했는지, 스포터를 켰는지,
  앱 브라우저·출력장치·볼륨을 확인하고 "테스트 소리"를 눌러 보세요.
- 그 밖의 것은 프로그램 안의 "사용 가이드" 탭과 manual 폴더의 설명서를 보세요.
"""


def validate_tree_target(source: Path, target: Path) -> None:
    source, target = source.resolve(), target.resolve()
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError('복사 원본과 겹치는 폴더에는 공유본을 만들 수 없습니다. 별도 폴더를 지정하세요.')


def source_alias(path: Path) -> bool:
    # is_junction() is unavailable on the launcher's older Python versions.
    return (path.is_symlink() or
            getattr(path.lstat(), 'st_reparse_tag', 0) == getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', 0xA0000003))


def validate_source_file(path: Path, root: Path) -> None:
    path, root = path.absolute(), root.absolute()
    if not path.is_relative_to(root):
        raise ValueError('공유본 원본 범위 밖의 파일입니다.')
    for part in (path, *path.parents):
        if part == root:
            break
        if source_alias(part):
            raise ValueError('공유본 원본에 파일 또는 폴더 링크가 있습니다. 일반 파일로 준비하세요.')
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('공유본 원본 파일이 없거나 허용한 범위 밖을 가리킵니다.')


def tree_files(source: Path, skip=lambda path: False) -> list[Path]:
    """Preflight the whole tree before writing; never traverse directory aliases."""
    if source.exists() and source_alias(source):
        raise ValueError('공유본 원본에 폴더 링크가 있습니다. 일반 폴더로 준비하세요.')
    files = []
    for path in source.rglob('*'):
        if source_alias(path):
            raise ValueError('공유본 원본에 폴더 링크가 있습니다. 일반 폴더로 준비하세요.')
        if path.is_dir() or '__pycache__' in path.parts or skip(path):
            continue
        validate_source_file(path, source)
        files.append(path)
    return files


def share_files(folder: Path) -> list[Path]:
    """Check an existing share before reading it for a ZIP, patch or public file list."""
    files = sorted(tree_files(folder))
    for path in files:
        name = path.relative_to(folder).as_posix()
        if private_asset(name) or retired_program_file(name):
            raise ValueError('공유본에 배포할 수 없는 개인 파일, 모델 또는 이전 버전 전용 파일이 있습니다.')
    return files


def copy_tree(source: Path, target: Path, skip=lambda path: False) -> int:
    validate_tree_target(source, target)
    count = 0
    for path in tree_files(source, skip):
        destination = target / path.relative_to(source)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)      # keeps times, so build/ stays newer than src/
        count += 1
    return count


def copy_public_voice_assets(root: Path, out: Path, folders: dict[str, Path]) -> int:
    """Copy the published dependency list, including number pieces and short-pack manifests.

    Private/custom recordings and review notes are not selected by this list.
    Missing local public files remain downloadable by the receiving installation.
    """
    from app_update import VoiceSync, voice_lists, digest
    manifests = voice_lists(root)
    if not manifests:
        raise ValueError('공개 음성 목록이 없습니다. --no-audio로 만들고 앱에서 빠진 음성을 받으세요.')
    source = VoiceSync(lambda: folders, root)
    destination = VoiceSync(lambda: {prefix: out / prefix for prefix in folders}, root)
    _, files = source.required()
    clips = 0
    for name, expected in files.items():
        if private_asset(name):
            raise ValueError('공개 음성 목록에 배포할 수 없는 개인 파일 또는 모델이 있습니다.')
        origin, target = source.target(name), destination.target(name)
        if origin is None or target is None:
            raise ValueError('공유본에 연결되지 않은 음성 경로입니다: ' + name)
        if not origin.is_file():
            continue
        if digest(origin) != expected:
            raise ValueError('공개 목록과 다른 음성 파일입니다: ' + name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origin, target)
        if digest(target) != expected:
            raise ValueError('복사 중 음성 파일이 변경되었습니다: ' + name)
        clips += target.suffix.lower() in {'.mp3', '.wav', '.ogg', '.opus', '.flac', '.m4a'}
    (out / 'releases').mkdir(exist_ok=True)
    manifest = manifests[-1][1]
    shutil.copy2(manifest, out / 'releases' / manifest.name)
    return clips


def personal_markers() -> dict[str, str]:
    """Strings that must not appear in the copy, by what they are. The values are never printed."""
    # The name in the home folder is what paths carry; a shell may report another login name.
    markers = {"Windows 사용자 이름": Path.home().name, "로그인 이름": getpass.getuser(), "데이터 폴더 경로": str(app_settings.data_dir())}
    try:
        key = json.loads(app_settings.key_path().read_text(encoding="utf-8"))
        markers.update({"Google 프로젝트 ID": key.get("project_id") or "", "Google 서비스 계정": key.get("client_email") or "",
                        "Google 키 ID": key.get("private_key_id") or ""})
    except (OSError, ValueError):
        pass
    try:
        markers["Garage61 토큰"] = (app_settings.data_dir() / app_settings.TOKEN_NAME).read_text(encoding="utf-8-sig").strip()
    except OSError:
        pass
    return {name: value for name, value in markers.items() if value and len(value) >= 4}


def scan(folder: Path, markers: dict[str, str]) -> list[tuple[str, str]]:
    from app_update import REPO
    owner, repository = REPO.lower().split('/', 1)
    public_references = (REPO.lower(), f'https://{owner}.github.io/{repository}/')
    found = []
    for path in folder.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES or path.stat().st_size > 30_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            continue
        public_safe = text
        for reference in public_references:
            public_safe = public_safe.replace(reference, '')
        for name, value in markers.items():
            # Match the existing repository audit's known public addresses only
            # for user-name markers. Credentials and private paths stay literal.
            candidate = public_safe if name in ('Windows 사용자 이름', '로그인 이름') else text
            if value.lower() in candidate:
                found.append((str(path.relative_to(folder)), name))
    return found


def overlay_runtime_scripts() -> set[str]:
    """Follow local HUD imports so future extractions cannot silently disappear from a share."""
    pending = list(REQUIRED_OVERLAY_SCRIPTS)
    found: set[str] = set()
    while pending:
        name = pending.pop()
        if name in found:
            continue
        found.add(name)
        source = ROOT / "scripts" / name
        if not source.is_file():
            continue
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"), filename=name)):
            modules = ([node.module or ""] if isinstance(node, ast.ImportFrom)
                       else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            for module in modules:
                local = module.split(".")[0]
                if not local.startswith("overlay_"):
                    continue
                filename = local + ".py"
                # Shared backend helpers are already copied by the backend's Python-file rule.
                if not (ROOT / "scripts" / filename).is_file() and (ROOT / "iRacing_Backend" / filename).is_file():
                    continue
                pending.append(filename)
    return found


def root_bat_scripts() -> set[str]:
    """Files in the scripts folder that the root bat files (설치.bat, 실행.bat) run."""
    found = set()
    for name in ROOT_FILES:
        if name.endswith(".bat") and (ROOT / name).is_file():
            text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
            found.update(re.findall(r"scripts[\\/]([\w.-]+\.(?:bat|py))", text, flags=re.IGNORECASE))
    return found


def validate_share_inputs() -> None:
    """Fail before copying if a known runtime part would be missing from a share."""
    missing = [name for name in sorted(root_bat_scripts())
               if name not in SCRIPTS or not (ROOT / "scripts" / name).is_file()]
    if missing:
        raise RuntimeError("설치.bat·실행.bat이 쓰는 파일이 공유본 목록에 없습니다: " + ", ".join(missing))
    missing = [name for name in sorted(overlay_runtime_scripts())
               if name not in SCRIPTS or not (ROOT / "scripts" / name).is_file()]
    if missing:
        raise RuntimeError("공유본에 필요한 오버레이 파일이 없습니다: " + ", ".join(missing))
    if not (ROOT / 'scripts' / 'assets' / 'podium-trophies.png').is_file():
        raise RuntimeError('공유본에 필요한 포디움 트로피 이미지가 없습니다.')
    requirements = ROOT / "iRacing_Backend" / "requirements_core.txt"
    try:
        lines = requirements.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise RuntimeError(f"핵심 패키지 목록을 읽을 수 없습니다: {requirements}") from error
    if not any(line.strip().lower().startswith("pillow") for line in lines):
        raise RuntimeError("오버레이에 필요한 Pillow가 requirements_core.txt에 없습니다.")


def zip_share(out: Path) -> Path:
    """The full installer: the share folder as one zip beside it, with the folder itself at the top."""
    import zipfile
    import make_patch
    target = out.with_name(out.name + ".zip")
    partial = target.with_name(target.name + ".part")
    files = share_files(out)
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in files:
            stored = path.suffix.lower() in make_patch.STORED   # already compressed: mp3, png, fonts
            archive.write(path, (Path(out.name) / path.relative_to(out)).as_posix(),
                          compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
    partial.replace(target)
    return target


def share_source_state(root: Path, include_audio: bool = False) -> tuple[dict, dict]:
    """Selected program bytes plus production-input metadata (no dotenv values)."""
    from launch_app import production_inputs
    from make_patch import digest, identity
    names = {name for name in ROOT_FILES if (root / name).exists()}
    for name in ROOT_FOLDERS:
        names.update(path.relative_to(root).as_posix() for path in tree_files(root / name)
                     if not exclude_program_file(path.relative_to(root).as_posix()))
    names.update(backend_files(root))
    names.update('scripts/' + name for name in SCRIPTS)
    names.add('scripts/assets/podium-trophies.png')
    if include_audio:
        from app_update import voice_lists
        manifests = voice_lists(root)
        if manifests:
            names.add(manifests[-1][1].relative_to(root).as_posix())
    files = {}
    for name in sorted(names):
        path = root / name
        validate_source_file(path, root)
        before = identity(path)
        sha = digest(path)
        if identity(path) != before:
            raise ValueError('공유본 확인 중 원본이 변경되었습니다.')
        files[name] = (before, sha)
    metadata = {path.relative_to(root).as_posix(): identity(path) if path.exists() else None
                for path in production_inputs(root)}
    return files, metadata


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "share" / "iracing-coach")
    parser.add_argument("--no-audio", action="store_true", help="다운로드한 음성 캐시는 제외합니다. 필수 내장 안내 음원은 포함합니다")
    parser.add_argument("--zip", action="store_true", help="처음 설치하는 사람에게 줄 전체 설치본 zip도 만듭니다")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        out = args.out.resolve()
        for name in ROOT_FOLDERS:
            validate_tree_target(ROOT / name, out)
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as error:
        print(f'공유본을 만들 수 없습니다: {error}')
        return 1
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        print(f"이미 내용이 있는 폴더입니다: {out}\n비어 있는 폴더를 지정하거나 그 폴더를 직접 지운 뒤 다시 실행하세요.")
        return 1
    from launch_app import build_is_current
    if not build_is_current(ROOT, ROOT / 'build'):
        print("빌드 입력·성공 기록이 없거나 오래되었습니다. python scripts/launch_app.py --build-production으로 다시 빌드하세요.")
        return 1
    try:
        validate_share_inputs()
        bundled_bridge_files(ROOT)
        for name in ROOT_FILES:
            if (ROOT / name).exists() or (ROOT / name).is_symlink():
                validate_source_file(ROOT / name, ROOT)
        for name in ROOT_FOLDERS:
            tree_files(ROOT / name, skip=lambda path: exclude_program_file(path.relative_to(ROOT).as_posix()))
        backend_files(ROOT)
        for name in SCRIPTS:
            validate_source_file(ROOT / 'scripts' / name, ROOT)
        validate_source_file(ROOT / 'scripts/assets/podium-trophies.png', ROOT)
        initial = share_source_state(ROOT, not args.no_audio)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"공유본을 만들 수 없습니다: {error}")
        return 1
    # Build and inspect privately. The requested output is published only after
    # source/freshness/privacy checks and all optional ZIP/record writes succeed.
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.share-', dir=out.parent) as temporary:
            stage = Path(temporary)
            staged = stage / out.name
            return prepare_share(staged, out, stage, args, initial)
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as error:
        print(f'공유본을 만들 수 없습니다: {error}')
        from make_patch import report_publication_debt
        report_publication_debt(getattr(error, 'publication_recovery_debt', []))
        return 1


def prepare_share(out: Path, published: Path, stage: Path, args, initial: tuple) -> int:
    from launch_app import build_is_current
    import make_patch
    out.mkdir()
    for name in ROOT_FILES:
        if (ROOT / name).is_file():
            shutil.copy2(ROOT / name, out / name)
    for name in ROOT_FOLDERS:
        print(f"{name}/ 복사 중...", flush=True)
        copy_tree(ROOT / name, out / name, skip=lambda path: exclude_program_file(path.relative_to(ROOT).as_posix()))
    copy_backend(ROOT, out)
    (out / "scripts").mkdir()
    for name in SCRIPTS:
        shutil.copy2(ROOT / "scripts" / name, out / "scripts" / name)
    (out/'scripts'/'assets').mkdir(exist_ok=True)
    shutil.copy2(ROOT/'scripts'/'assets'/'podium-trophies.png',out/'scripts'/'assets'/'podium-trophies.png')

    source, data = app_settings.data_dir(), out / "data"
    data.mkdir()
    for name in DATA_FILES:
        if (source / name).is_file():
            shutil.copy2(source / name, data / name)
    clips = 0
    if not args.no_audio:
        from prepare_radio_audio import cache_directory
        database = os.getenv('IRACING_VOICE_DB_PATH', '').strip()
        voice_data = Path(database).expanduser().parent if database else source
        print('공개 음성·숫자 조각·짧은 팩 복사 중...', flush=True)
        clips = copy_public_voice_assets(ROOT, out, {
            'data/radio_audio/': cache_directory(),
            'data/spotter_audio/': app_settings.spotter_audio_dir(),
            'data/short_radio/': voice_data / 'short_radio',
            'data/reviewed_radio/': voice_data / 'reviewed_radio',
        })
    fallbacks = sorted((out / 'iRacing_Backend/radio_fallbacks').glob('*.ogg'))
    fallback_bytes = sum(path.stat().st_size for path in fallbacks)
    accounting = {'downloaded_voice_cache_files': clips,
                  'built_in_fallback_audio_files': len(fallbacks), 'built_in_fallback_audio_bytes': fallback_bytes}
    (out / 'share-audio-accounting.json').write_text(json.dumps(accounting, indent=2), encoding='utf-8')
    audio_note = (f'다운로드한 음성 캐시 {clips:,}개와 필수 내장 안내 음원 {len(fallbacks)}개 '
                  f'({fallback_bytes:,}바이트)를 포함합니다. 설정에 따라 빠진 음성을 받아 주세요.')
    (out / "처음 실행.txt").write_text(FIRST_RUN.replace("{version}", make_patch.version_of(out)).replace("{audio_note}", audio_note), encoding="utf-8-sig")

    size = sum(path.stat().st_size for path in out.rglob("*") if path.is_file())
    print(f"\n공유본: {published}\n크기 {size / 1e9:.2f} GB · 다운로드 음성 캐시 {clips:,}개 · 필수 내장 음원 {len(fallbacks)}개 ({fallback_bytes:,}바이트)")
    found = scan(out, personal_markers())
    if found:
        print("\n개인 정보로 보이는 내용이 남아 있습니다. 공유하기 전에 확인하세요:")
        for path, name in found:
            print(f"  {path}: {name}")
        return 2
    print("개인 정보 검사: 사용자 이름, 데이터 폴더 경로, Google 프로젝트·계정·키 ID, Garage61 토큰이 들어 있는 파일이 없습니다.")
    outputs = [(out, published)]
    snapshot = make_patch.listing(out)
    record_output = make_patch.stage_record(out, stage) if not args.no_audio else None
    if record_output:
        outputs.append(record_output)
    if args.zip:
        print("전체 설치본 압축 중...", flush=True)
        archive = zip_share(out)
        with zipfile.ZipFile(archive) as check:
            if set(check.namelist()) != {out.name + '/' + name for name in snapshot}:
                raise ValueError('설치본 압축 목록과 스냅샷이 다릅니다.')
            for name, sha in snapshot.items():
                if make_patch.archive_digest(check, out.name + '/' + name) != sha:
                    raise ValueError('설치본 압축 파일과 스냅샷이 다릅니다.')
        archive_sha = make_patch.digest(archive)
        outputs.append((archive, published.with_name(published.name + '.zip')))
    # Recheck at the actual publication boundary, including unchanged media and
    # production config additions/removals. An extracted receiver has a different
    # timestamp contract; its launcher fallback remains unchanged.
    def verify_publication():
        if not build_is_current(ROOT, ROOT / 'build') or share_source_state(ROOT, not args.no_audio) != initial:
            raise ValueError('공유본 생성 중 원본 또는 빌드 입력이 변경되었습니다.')
        if make_patch.listing(out) != snapshot:
            raise ValueError('게시 전에 공유본 스냅샷이 변경되었습니다.')
        if args.zip and make_patch.digest(archive) != archive_sha:
            raise ValueError('게시 전에 설치본 압축 파일이 변경되었습니다.')
        if not args.no_audio:
            record_path = record_output[0] if record_output else make_patch.RELEASES / f'{make_patch.version_of(out)}.json'
            if json.loads(record_path.read_text(encoding='utf-8')) != {'version': make_patch.version_of(out), 'files': snapshot}:
                raise ValueError('게시 전에 공유본 버전 기록이 변경되었습니다.')
        for name, (_, sha) in initial[0].items():
            if snapshot.get(name) != sha:
                raise ValueError('복사본과 확인한 원본 스냅샷이 다릅니다.')
    make_patch.report_publication_debt(make_patch.publish_outputs(outputs, {record_output[1]} if record_output else set(), verify_publication))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
