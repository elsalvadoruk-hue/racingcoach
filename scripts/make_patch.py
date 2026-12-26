"""Make a small update to unzip over a shared copy that people already use.

    1. raise APP_VERSION in iRacing_Backend/backend_api.py (and "version" in package.json), build the screen
    2. python scripts/make_share_copy.py --out share/iracing-coach-1.0.1     (the full new copy, checked for personal data)
    3. python scripts/make_patch.py --from 1.0.0 --new share/iracing-coach-1.0.1

The patch holds the program (always all of it: a few megabytes) and, of the large parts
(track maps, voice clips), only what the old version did not have or has differently.
It never holds anything from data/ except new voice clips, so unzipping it over the old
folder leaves the receiver's records, settings, Google key, Garage61 token, confirmed
corner numbers and measured pit facts as they are.

What each version contained is kept in releases/<version>.json, written by make_share_copy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import zipfile

from audit_git import BUNDLED_RADIO, FALLBACK_FOLDER, private_asset

ROOT = Path(__file__).resolve().parents[1]
RELEASES = ROOT / "releases"
# Compared with the old version file by file; everything else is small and always goes in.
LARGE = ("build/track-maps/", "public/track-maps/")
# The receiver's own: shipped once with the first copy, changed by their use ever since.
NEVER = ("data/",)
STORED = {".mp3", ".png", ".jpg", ".jpeg", ".webp", ".zip", ".woff", ".woff2"}

NOTE = """iRacing 주행 코치 업데이트 {old} → {new}

■ 먼저 확인: 순서대로 적용합니다

이 파일은 {old} 버전에만 맞습니다. 적용하기 전에 "설정" 탭 맨 위의 버전이 {old}인지 확인하세요.

- 업데이트는 버전 순서대로 하나씩 적용합니다. 예: 1.0.0 → 1.0.1 → 1.0.2 → 1.1.0 → 1.2.0
- 건너뛰지 마세요. 업데이트 파일에는 바로 앞 버전 뒤에 새로 생긴 음성만 들어 있습니다.
  건너뛰면 그 사이에 추가된 음성이 빠져서 일부 안내가 소리 없이 지나갑니다.
- 이미 건너뛰었다면: 빠뜨린 버전의 파일부터 순서대로 다시 풀고, 마지막에 가장 새 버전의 파일을 한 번 더 풉니다.
- 처음 설치하는 사람은 업데이트 파일이 필요 없습니다. 최신 전체 설치본(iracing-coach-{new}.zip)만 받으면 됩니다.

■ 적용 방법

1. 주행 코치를 끕니다. (실행.bat으로 뜬 검은 창을 닫습니다)
2. 이 압축 파일을 주행 코치 폴더(실행.bat이 있는 폴더)에 풉니다.
   "같은 이름의 파일이 있습니다"라고 물으면 모두 덮어쓰기를 고릅니다.
3. 실행.bat으로 다시 켭니다. "설정" 탭 맨 위의 버전이 {new}(으)로 바뀌었는지 확인하세요.
{install}
■ 그대로 남는 것

이 업데이트는 프로그램만 바꿉니다. data 폴더의 내 것은 건드리지 않습니다.
- 분석 기록, 음성 메모, 주행 파일 폴더 설정
- Google 키, Garage61 토큰
- 확정한 코너 번호, 쌓인 피트 기록
- 스포터·피트월 설정, 출력장치 선택 (브라우저에 저장된 것)

새로 추가된 음성 {clips:,}개는 data 폴더에 더해집니다. 기존 음성은 그대로입니다.

■ 잘못됐을 때

덮어쓰기 전에 폴더를 통째로 복사해 두면 그 복사본으로 되돌릴 수 있습니다.
{notes}"""


def release_notes(folder: Path, version: str) -> str:
    """The block of this version from the copy's patch notes, to go under the instructions."""
    file = folder / "패치 노트.txt"
    if not file.is_file():
        raise ValueError(f"새 공유본에 패치 노트.txt가 없습니다: {file}")
    found = re.search(rf"^■ {re.escape(version)}\b[^\n]*\n(.*?)(?=^■ |\Z)", file.read_text(encoding="utf-8-sig"), re.MULTILINE | re.DOTALL)
    if not found or not found[1].strip():
        raise ValueError(f"패치 노트.txt에 {version} 블록이 없습니다. 배포 전에 사용자용 변경 내용을 먼저 적으세요.")
    return f"\n■ {version}에서 달라진 것\n\n{found[1].strip()}\n"


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def archive_digest(archive: zipfile.ZipFile, name: str) -> str:
    sha = hashlib.sha256()
    with archive.open(name) as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            sha.update(block)
    return sha.hexdigest()


def listing(folder: Path) -> dict[str, str]:
    """Every file of a shared copy with its hash, by its path with forward slashes."""
    from make_share_copy import share_files
    return {path.relative_to(folder).as_posix(): digest(path) for path in share_files(folder)}


def identity(path: Path) -> tuple:
    value = path.stat()
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def publication_identity(value) -> tuple:
    """Identity fields that survive replacing a published path on Windows.

    Windows exposes creation time as ``st_ctime_ns``.  When a staged file or
    directory is moved over an existing destination, that value can remain
    tied to the destination name even though the inode, size, and contents are
    those of the staged object.  Keep ctime in source snapshots, where it helps
    detect changes, but exclude it from publication ownership checks.
    """
    if hasattr(value, 'st_dev'):
        return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns)
    return value[:4]


def source_state(folder: Path) -> dict:
    """Bind path identity and content, including large files omitted from the ZIP."""
    from make_share_copy import share_files
    from app_update import canonical_path
    state, aliases = {}, set()
    for path in share_files(folder):
        canonical = canonical_path(path.relative_to(folder).as_posix())
        if canonical in aliases:
            raise ValueError('스냅샷에 중복 경로 별칭이 있습니다.')
        aliases.add(canonical)
        before = identity(path)
        sha = digest(path)
        if before != identity(path):
            raise ValueError('스냅샷 확인 중 원본이 변경되었습니다.')
        state[path.relative_to(folder).as_posix()] = (before, sha)
    return state


def capture_snapshot(folder: Path, target: Path) -> dict:
    """Capture every input once, then verify the held copy and original identities."""
    state = source_state(folder)
    for name, (before, sha) in state.items():
        source, destination = folder / name, target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        with source.open('rb') as reader, destination.open('xb') as writer:
            held = os.fstat(reader.fileno())
            # Windows stat() reports creation time as ctime on older Python,
            # while fstat() can report last-write time. Compare shared identity
            # fields here and retain full path metadata for the later recheck.
            if (held.st_dev, held.st_ino, held.st_size, held.st_mtime_ns) != before[:4]:
                raise ValueError('캡처 전에 원본이 교체되었습니다.')
            shutil.copyfileobj(reader, writer, 1 << 20)
        if digest(destination) != sha or identity(source) != before:
            raise ValueError('캡처 중 원본이 변경되었습니다.')
        shutil.copystat(source, destination)
    if source_state(folder) != state:
        raise ValueError('캡처 중 원본 목록이 변경되었습니다.')
    return state


def _publication_state(path: Path, recovery: bool = False):
    """A pre-held namespace/identity description, also usable after stat failure."""
    def info(p):
        if not recovery:
            return publication_identity(identity(p))
        value = os.lstat(p)
        if stat.S_ISLNK(value.st_mode) or getattr(value, 'st_reparse_tag', 0):
            raise ValueError('Publication recovery refuses a path alias.')
        return publication_identity(value)
    value = os.lstat(path)
    if stat.S_ISLNK(value.st_mode) or getattr(value, 'st_reparse_tag', 0):
        raise ValueError('Publication refuses a path alias.')
    if stat.S_ISDIR(value.st_mode):
        return {str(p.relative_to(path)): info(p) for p in (path, *path.rglob('*'))}
    if not stat.S_ISREG(value.st_mode):
        raise ValueError('Publication requires ordinary files or directories.')
    return info(path)


def publish_outputs(outputs: list[tuple[Path, Path]], immutable: set[Path] | None = None, verify=None, post_verify=None, expected_states=None) -> list[dict]:
    """Publish already verified outputs; roll back each owned write on failure.

    Immutable records use an exclusive hard link, never a check-then-overwrite.
    Register staged identity and backup recovery before each mutation. Primary
    failures are re-raised with publication_recovery_debt (and exception notes),
    after every independent safe restoration has been attempted. Unprovable or
    foreign targets are left in place with their prior backup retained. A committed
    success returns any old-backup cleanup debt; it is never reclassified as failure.
    """
    immutable = immutable or set()
    entries = []
    try:
        if verify is not None:
            verify()
        for staged, target in outputs:
            captured = _publication_state(staged)
            if expected_states is not None and captured != expected_states[staged]:
                raise ValueError('Staged publication identity differs from its reviewed pins.')
            entry = {'target': target, 'expected': captured,
                     'backup': None, 'prior': None, 'quarantine': None, 'attempted': False, 'published': False}
            entries.append(entry)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target in immutable:
                os.link(staged, target)
            else:
                if target.exists():
                    entry['prior'] = _publication_state(target)
                    handle, name = tempfile.mkstemp(prefix='.publish-prior-', dir=target.parent)
                    os.close(handle)
                    backup = Path(name)
                    backup.unlink()
                    entry['backup'] = backup
                    os.replace(target, backup)
                entry['attempted'] = True
                os.replace(staged, target)
            entry['published'] = True
            # A failure here is safe: all recovery data already exists.
            if _publication_state(target) != entry['expected']:
                raise RuntimeError('Published target identity changed.')
        if post_verify is not None:
            post_verify()  # before commit and before any prior backup cleanup
    except BaseException as primary:
        debt = []
        for entry in reversed(entries):
            target, backup = entry['target'], entry['backup']
            try:
                try:
                    current = _publication_state(target, recovery=True)
                except FileNotFoundError:
                    current = None
                if current == entry['expected'] and (entry['published'] or entry['attempted'] or target in immutable):
                    # Retire into a private transaction name before deletion. A
                    # foreign replacement of the public name is never unlinked.
                    handle, name = tempfile.mkstemp(prefix='.publish-rollback-', dir=target.parent)
                    os.close(handle)
                    quarantine = Path(name)
                    quarantine.unlink()
                    entry['quarantine'] = quarantine
                    os.rename(target, quarantine)
                    if _publication_state(quarantine, recovery=True) != entry['expected']:
                        raise RuntimeError('Target changed at rollback retirement; preserving it.')
                    if isinstance(current, dict):
                        shutil.rmtree(quarantine)
                    else:
                        quarantine.unlink()
                    entry['quarantine'] = None
                    current = None
                elif current == entry['prior'] and (backup is None or not backup.exists()):
                    continue  # the prior target was never moved
                elif current is not None and (entry['published'] or backup is not None):
                    debt.append({'target': str(target), 'backup': str(backup) if backup else None,
                                 'operation': 'restore', 'reason': 'foreign_or_changed_target'})
                    continue
                if backup is not None and backup.exists():
                    if _publication_state(backup, recovery=True) != entry['prior']:
                        raise RuntimeError('Prior backup identity changed; retaining it for recovery.')
                    # Windows rename refuses an existing destination atomically;
                    # never replace a foreign file introduced during restoration.
                    if current is None:
                        os.rename(backup, target)
            except BaseException as secondary:
                quarantine = entry['quarantine']
                if quarantine is not None:
                    try:
                        os.rename(quarantine, target)  # Windows no-replace
                        entry['quarantine'] = None
                    except FileNotFoundError:
                        entry['quarantine'] = None
                    except BaseException as restore_error:
                        if hasattr(secondary, 'add_note'):
                            secondary.add_note('Retired output retained: ' + str(quarantine) + ': ' + str(restore_error))
                debt.append({'target': str(target), 'backup': str(backup) if backup else None,
                             'quarantine': str(entry['quarantine']) if entry['quarantine'] else None,
                             'operation': 'rollback', 'reason': type(secondary).__name__ + ': ' + str(secondary)})
        primary.publication_recovery_debt = debt
        if debt and hasattr(primary, 'add_note'):
            primary.add_note('Publication recovery debt: ' + json.dumps(debt, ensure_ascii=True))
        raise
    debt = []
    for entry in entries:
        backup = entry['backup']
        if backup is None:
            continue
        try:
            if _publication_state(backup, recovery=True) != entry['prior']:
                raise RuntimeError('Prior backup identity changed.')
            if backup.is_dir():
                shutil.rmtree(backup)
            else:
                backup.unlink(missing_ok=True)
        except (OSError, RuntimeError, ValueError) as error:
            debt.append({'target': str(entry['target']), 'backup': str(backup),
                         'operation': 'committed_backup_cleanup', 'reason': type(error).__name__ + ': ' + str(error)})
    return debt


def report_publication_debt(debt: list[dict]) -> None:
    for item in debt:
        print('출력 복구·백업 정리 확인 필요: ' + json.dumps(item, ensure_ascii=False))


def stage_record(folder: Path, directory: Path) -> tuple[Path, Path] | None:
    version = version_of(folder)
    target = RELEASES / f'{version}.json'
    value = {'version': version, 'files': listing(folder)}
    if target.exists():
        if json.loads(target.read_text(encoding='utf-8')) != value:
            raise ValueError('기존 버전 기록과 스냅샷이 다릅니다.')
        return None
    staged = directory / 'release-record.json'
    staged.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    return staged, target


def version_of(folder: Path) -> str:
    source = folder / "iRacing_Backend" / "backend_api.py"
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ValueError(f"공유본 버전 파일을 읽을 수 없습니다: {source}. make_share_copy로 만든 새 공유본 폴더를 지정하세요.") from error
    found = re.search(r'^APP_VERSION = "([^"]+)"', text, re.MULTILINE)
    if not found:
        raise ValueError("APP_VERSION을 찾을 수 없습니다: " + str(source))
    if not re.fullmatch(r'\d+\.\d+\.\d+', found[1]):
        raise ValueError('APP_VERSION 형식이 잘못되었습니다.')
    return found[1]


def record(folder: Path, overwrite: bool = False) -> Path | None:
    """Keep what this version contains, for patches made later. The first record of a version stays."""
    target = RELEASES / f"{version_of(folder)}.json"
    if target.exists() and not overwrite:
        return None
    RELEASES.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.record-', dir=RELEASES) as temporary:
        staged = Path(temporary) / 'record.json'
        staged.write_text(json.dumps({"version": version_of(folder), "files": listing(folder)}, ensure_ascii=False), encoding="utf-8")
        report_publication_debt(publish_outputs([(staged, target)], set() if overwrite else {target}))
    return target


def choose(old: dict[str, str], new: dict[str, str], published=None) -> list[str]:
    """Paths of the new copy that belong in the patch."""
    chosen = []
    from app_update import canonical_path, _kept, VOICE_PREFIXES, voice_lists, _read_list
    from make_share_copy import exclude_program_file
    if published is None:
        lists = voice_lists(ROOT)
        published = _read_list(lists[-1][1]) if lists else {}
    for path, value in new.items():
        canonical = canonical_path(path)
        if canonical.startswith(FALLBACK_FOLDER.casefold()) and BUNDLED_RADIO.get(path) != value:
            raise ValueError(f'내장 안내 음원이 승인한 파일과 다릅니다: {path}')
        voice = canonical.startswith(VOICE_PREFIXES)
        if not voice and exclude_program_file(path):
            continue
        if voice:
            if private_asset(path) or published.get(path) != value:
                continue
            if canonical == "data/reviewed_radio/manifest.json" and path in old:
                continue  # The receiver may have replaced the first public selection.
        large = voice or canonical.startswith(LARGE)
        if _kept(path) and not voice:
            continue                                  # the receiver's own data: never replaced
        if large and old.get(path) == value:
            continue                                  # they have it already
        chosen.append(path)
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="old", required=True, help="받는 사람들이 쓰고 있는 버전 (예: 1.0.0)")
    parser.add_argument("--new", type=Path, required=True, help="make_share_copy로 만든 새 버전 폴더")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not re.fullmatch(r'\d+\.\d+\.\d+', args.old):
        print('이전 버전 형식이 잘못되었습니다.')
        return 1
    baseline = RELEASES / f"{args.old}.json"
    if not baseline.is_file():
        print(f"{args.old} 버전의 기록이 없습니다: {baseline}")
        return 1
    folder = args.new.resolve()
    try:
        new_version = version_of(folder)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"패치를 만들 수 없습니다: {error}")
        return 1
    if new_version == args.old:
        print(f"새 폴더의 버전이 {args.old} 그대로입니다. APP_VERSION을 올리고 공유본을 다시 만드세요.")
        return 1
    out = (args.out or ROOT / "share" / f"iracing-coach-patch-{args.old}-to-{new_version}.zip").resolve()
    if out.is_relative_to(folder) or out in (baseline.resolve(), (RELEASES / f'{new_version}.json').resolve()):
        print('패치를 만들 수 없습니다: 출력은 새 공유본과 버전 기록 원본을 덮어쓰지 않는 별도 경로로 지정하세요.')
        return 1
    try:
        old = json.loads(baseline.read_text(encoding="utf-8"))["files"]
        # Reject linked inputs before creating even an empty output directory.
        if not out.parent.exists():
            from make_share_copy import share_files
            share_files(folder)
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.patch-', dir=out.parent) as temporary:
            stage = Path(temporary)
            snapshot = stage / 'source'
            state = capture_snapshot(folder, snapshot)
            new = {name: item[1] for name, item in state.items()}
            if version_of(snapshot) != new_version:
                raise ValueError('캡처 중 버전이 변경되었습니다.')
            release = release_notes(snapshot, new_version)
            from app_update import canonical_path, VOICE_PREFIXES, voice_lists, _read_list
            lists = voice_lists(snapshot)
            chosen = choose(old, new, _read_list(lists[-1][1]) if lists else {})
            clips = sum(1 for path in chosen if canonical_path(path).startswith(VOICE_PREFIXES)
                        and Path(path).suffix.lower() in {'.mp3', '.wav', '.ogg', '.opus', '.flac', '.m4a'})
            requirements = any(path.startswith("iRacing_Backend/requirements") and old.get(path) != new[path] for path in chosen)
            install = "\n   이번 업데이트는 필요한 패키지가 바뀌었습니다. 켜기 전에 설치.bat을 한 번 더 실행하세요.\n" if requirements else ""
            note = NOTE.format(old=args.old, new=new_version, clips=clips, install=install, notes=release)
            staged_note, staged_zip = stage / 'note.txt', stage / 'patch.zip'
            staged_note.write_bytes(('\ufeff' + note).encode('utf-8'))
            with zipfile.ZipFile(staged_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
                archive.writestr("업데이트 안내.txt", "\ufeff" + note)
                for path in chosen:
                    source = snapshot / path
                    archive.write(source, path, zipfile.ZIP_STORED if source.suffix.lower() in STORED else zipfile.ZIP_DEFLATED)
            with zipfile.ZipFile(staged_zip) as archive:
                if set(archive.namelist()) != set(chosen) | {'업데이트 안내.txt'}:
                    raise ValueError('압축 파일 목록과 스냅샷이 다릅니다.')
                if archive.read('업데이트 안내.txt') != ('\ufeff' + note).encode('utf-8'):
                    raise ValueError('압축 파일의 안내문이 다릅니다.')
                for path in chosen:
                    if archive_digest(archive, path) != new[path]:
                        raise ValueError('압축 파일과 스냅샷이 다릅니다.')
            archive_sha = digest(staged_zip)
            record_output = stage_record(snapshot, stage)
            outputs = [(staged_zip, out), (staged_note, out.with_name(f"패치 방법 {args.old}-to-{new_version}.txt"))]
            if record_output:
                outputs.append(record_output)
            def verify_publication():
                if source_state(folder) != state or listing(snapshot) != new:
                    raise ValueError('게시 전에 원본 또는 스냅샷이 변경되었습니다.')
                if staged_note.read_bytes() != ('\ufeff' + note).encode('utf-8'):
                    raise ValueError('게시 전에 안내문이 변경되었습니다.')
                if digest(staged_zip) != archive_sha:
                    raise ValueError('게시 전에 압축 파일이 변경되었습니다.')
                target_record = record_output[0] if record_output else RELEASES / f'{new_version}.json'
                if json.loads(target_record.read_text(encoding='utf-8')) != {'version': new_version, 'files': new}:
                    raise ValueError('게시 전에 버전 기록이 변경되었습니다.')
            report_publication_debt(publish_outputs(outputs, {record_output[1]} if record_output else set(), verify_publication))
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as error:
        print(f"패치를 만들 수 없습니다: {error}")
        report_publication_debt(getattr(error, 'publication_recovery_debt', []))
        return 1
    gone = sorted(path for path in old if path not in new and not path.startswith(NEVER))
    print(f"패치: {out}\n크기 {out.stat().st_size / 1e6:.1f} MB · 파일 {len(chosen):,}개 (새 음성 {clips:,}개)")
    print(f"data 폴더에서 들어간 것: 새 음성뿐 · 받는 사람의 기록·설정·키·코너 번호·피트 기록은 들어 있지 않습니다.")
    if requirements:
        print("필요한 패키지가 바뀌었습니다. 안내문에 설치.bat을 다시 실행하라고 적었습니다.")
    if gone:
        print(f"새 버전에서 없어진 파일 {len(gone)}개는 받는 쪽 폴더에 남습니다(동작에는 영향 없음). 예: {gone[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
