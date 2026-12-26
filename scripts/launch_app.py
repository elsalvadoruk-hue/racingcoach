"""Double-click launcher: supervise the API and the screen without npm commands.

An authored screen uses its successful build-input receipt. Extracted copies
retain their static-screen fallback without Node or development tools.

An update the screen downloaded (iRacing_Backend/app_update.py) is copied over the program here,
before anything starts. When the screen asks to apply it right away the backend exits with
app_update.RESTART_EXIT and this launcher starts itself again, so the new launcher does the copying.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import stat
import uuid
import time
import urllib.error
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "iRacing_Backend"))
import app_update  # noqa: E402  (standard library only)

# Ports few other programs use; 8000 and 3001 collided with development tools too often.
API_PORT = 24158
API_URL = f"http://localhost:{API_PORT}"
UI_PORT = 24157
UI_URL = f"http://localhost:{UI_PORT}"
LOG_DIR = ROOT / "logs"
BUILD_DIR = ROOT / "build"
USE_DEV_SERVER = False
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def read_http(url: str) -> bytes | None:
    try:
        with HTTP.open(url, timeout=1) as response:
            return response.read(256_000) if response.status == 200 else None
    except (OSError, urllib.error.URLError):
        return None


def api_ready() -> bool:
    data = read_http(f"{API_URL}/openapi.json")
    if not data:
        return False
    try:
        return json.loads(data).get("info", {}).get("title") == "iRacing Telemetry Setup Tuner"
    except (ValueError, AttributeError):
        return False


def require_current_api() -> None:
    """Do not report a successful relaunch while reusing an older API."""
    try:
        spec = json.loads(read_http(f"{API_URL}/openapi.json") or b'{}')
        paths = spec.get('paths', {})
        # Routes added recently: an older server lacks them and must not be reused.
        supported = ('post' in paths.get('/api/lmu/telemetry/import', {})
                     and 'put' in paths.get('/api/session-logs/auto', {})
                     and {'get', 'post'}.issubset(paths.get('/api/driver-history/refresh', {}))
                     and {'get', 'post'}.issubset(paths.get('/api/driver-history/library', {}))
                     and 'post' in paths.get('/api/driver-history/library/pause', {})
                     and 'get' in paths.get('/api/driver-journal', {})
                     and {'put', 'delete'}.issubset(paths.get('/api/driver-journal/feelings/{drive_id}', {}))
                     and 'post' in paths.get('/api/driver-journal/challenges', {})
                     and 'post' in paths.get('/api/driver-journal/reconcile', {})
                     and 'get' in paths.get('/api/driver-results', {})
                     and 'get' in paths.get('/api/tire-overlay', {})
                     and 'put' in paths.get('/api/tire-overlay/settings', {}))
    except (ValueError, AttributeError, TypeError):
        supported = False
    if not supported:
        raise RuntimeError("이전 분석 서버가 계속 실행 중이어서 새 기능을 적용할 수 없습니다."
                           "\n기존 실행.bat 창을 모두 닫은 뒤 다시 실행하세요. 브라우저를 닫는 것만으로는 서버가 종료되지 않습니다.")


def ui_ready() -> bool:
    data = read_http(UI_URL)
    if not data:
        return False
    expected = (ROOT / "public" / "index.html").read_text(encoding="utf-8")
    title = re.search(r"<title>.*?</title>", expected, re.DOTALL)
    return bool(title and title.group() in data.decode("utf-8", errors="replace"))


def port_busy(port: int) -> bool:
    # A bind probe also rejects recently closed sockets in TIME_WAIT on Windows.
    # Probe active IPv4 and IPv6 listeners so an immediate restart still works.
    for address in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((address, port), timeout=.3):
                return True
        except OSError:
            continue
    return False


def production_inputs(root: Path) -> list[Path]:
    """CRA production inputs; dotenv order matches react-scripts/config/env.js.

    Only metadata is needed here. Never load or log potentially private dotenv values.
    Development/test dotenv files do not participate in a production build.
    """
    names = ("package.json", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock",
             "jsconfig.json", "tsconfig.json", "tailwind.config.js", "postcss.config.js",
             ".browserslistrc", "browserslist",
             ".env.production.local", ".env.local", ".env.production", ".env")
    sources = [root / name for name in names]
    for folder in ("src", "public"):
        sources.append(root / folder)
        sources.extend((root / folder).rglob("*"))
    return sources


BUILD_RECEIPT = '.production-build-receipt.json'
BUILD_LOCK = '.production-build.lock'
BUILD_RECEIPT_FORMAT = 'iracing-production-build-v1'
PROMOTION_LOCK = '.production-promotion.lock'


def _build_file_state(path: Path, contents: bool = True) -> dict:
    """Metadata identity plus optional content hash; dotenv values are never read."""
    before = path.lstat()
    if stat.S_ISLNK(before.st_mode) or getattr(before, 'st_reparse_tag', None) == getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', -1):
        raise ValueError('Build input/output aliases are not supported.')
    if not (stat.S_ISREG(before.st_mode) or stat.S_ISDIR(before.st_mode)):
        raise ValueError('Build inputs and outputs must be ordinary files or directories.')
    state = {'device': before.st_dev, 'inode': before.st_ino, 'bytes': before.st_size,
             'mtime_ns': before.st_mtime_ns, 'ctime_ns': before.st_ctime_ns,
             'kind': 'directory' if stat.S_ISDIR(before.st_mode) else 'file'}
    if contents and state['kind'] == 'file':
        if (path.name.casefold() == '.env' or path.name.casefold().startswith('.env.') or path.name.casefold() in ('gcp-key.json', 'garage61_api_token.txt')
                or path.suffix.casefold() in ('.db', '.sqlite', '.sqlite3')):
            raise ValueError('Private configuration/database files are not build assets.')
        sha = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1 << 20), b''):
                sha.update(block)
        state['sha256'] = sha.hexdigest()
    after = path.lstat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('Build input/output changed while being captured.')
    return state


def _file_states(root, paths, *, inputs, pool):
    """Batch the same per-file checks without sharing a mutable result across workers."""
    def capture(batch):
        result = {}
        for path in batch:
            name = path.relative_to(root).as_posix()
            if inputs:
                dotenv = path.name == '.env' or path.name.startswith('.env.')
                result[name] = _build_file_state(path, not dotenv) if path.exists() else None
            elif path.name != BUILD_RECEIPT and path.is_file():
                result[name] = _build_file_state(path)
        return result

    if pool is None or len(paths) < 64:
        return capture(paths)
    batches = (paths[i:i+32] for i in range(0, len(paths), 32))
    result = {}
    for batch in pool.map(capture, batches):
        result.update(batch)
    return result


def production_input_state(root: Path, *, pool=None) -> dict:
    """Include absent optional root inputs and every src/public member.

    No project-root directory time, process environment or installed dependency
    identity is inferred from this receipt. Root-relative names contain no values.
    """
    return _file_states(root, sorted(production_inputs(root)), inputs=True, pool=pool)


def _production_output_state(build_dir: Path, *, pool=None) -> dict:
    return _file_states(build_dir, sorted(build_dir.rglob('*')), inputs=False, pool=pool)


def _cleanup_build(primary, actions):
    debt, failures = [], []
    for operation, path, action in actions:
        try:
            action()
        except BaseException as error:
            failures.append(error)
            debt.append({'operation': operation, 'path': str(path), 'reason': type(error).__name__ + ': ' + str(error),
                         'retained_paths': getattr(error, 'build_cleanup_paths', []), 'notes': getattr(error, '__notes__', [])})
    if debt:
        error = primary or failures[0]
        error.build_cleanup_debt = getattr(error, 'build_cleanup_debt', []) + debt
        if hasattr(error, 'add_note'):
            error.add_note('Build cleanup debt: ' + json.dumps(debt, ensure_ascii=True))
        if primary is None:
            raise error
    return debt


def _marker_id(path: Path) -> tuple:
    value = os.lstat(path)
    if not stat.S_ISREG(value.st_mode) or value.st_nlink != 1 or getattr(value, 'st_reparse_tag', 0):
        raise ValueError('Ownership marker is not an exclusive ordinary file.')
    return value.st_dev, value.st_ino


def _check_owned_marker(path: Path, identity: tuple | None, token: str) -> None:
    if identity is None or _marker_id(path) != identity or path.read_text(encoding='utf-8') != token:
        raise ValueError('Ownership marker was substituted; preserving it.')


def _remove_owned_marker(path: Path, identity: tuple | None, token: str) -> None:
    _check_owned_marker(path, identity, token)
    retired = path.with_name('.build-lock-cleanup-' + uuid.uuid4().hex)
    os.rename(path, retired)
    try:
        _check_owned_marker(retired, identity, token)
        retired.unlink()
    except BaseException as primary:
        try:
            os.rename(retired, path)  # Windows no-replace; never remove a foreign lock
        except BaseException as secondary:
            primary.build_cleanup_paths = [str(retired)]
            if hasattr(primary, 'add_note'):
                primary.add_note('Retained lock marker: ' + str(retired) + ': ' + str(secondary))
        raise


def _produce_build(command, root, build_dir, runner=None, environment=None, finalize=None) -> int:
    receipt = build_dir / BUILD_RECEIPT
    lock = root / BUILD_LOCK
    lock_stream = lock.open('x', encoding='utf-8')
    lock_id, primary, successful, invalidate_receipt = None, None, False, False
    token = uuid.uuid4().hex
    try:
        held = os.fstat(lock_stream.fileno())
        lock_id = (held.st_dev, held.st_ino)
        lock_stream.write(token)
        lock_stream.flush()
        if (root / PROMOTION_LOCK).exists():
            raise ValueError('A build promotion is in progress.')
        invalidate_receipt = True
        receipt.unlink(missing_ok=True)
        inputs = production_input_state(root)
        previous_index = _build_file_state(build_dir / 'index.html') if (build_dir / 'index.html').is_file() else None
        started = datetime.datetime.now(datetime.timezone.utc).isoformat()
        kwargs = {'cwd': root, 'check': False}
        if environment is not None:
            kwargs['env'] = environment
            lock_stream.close()  # only the owned marker state spans the external builder
        result = (runner or subprocess.run)(command, **kwargs)
        if result.returncode:
            return result.returncode
        _check_owned_marker(lock, lock_id, token)
        if production_input_state(root) != inputs:
            raise ValueError('Production inputs or build ownership changed during the build.')
        provenance = finalize() if finalize is not None else None
        outputs = _production_output_state(build_dir)
        if 'index.html' not in outputs or outputs['index.html'] == previous_index:
            raise ValueError('The successful build did not produce a new index.html; no success receipt was written.')
        value = {'format': BUILD_RECEIPT_FORMAT, 'producer': 'launch_app.build_production',
                 'started_utc': started, 'completed_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 'inputs': inputs, 'outputs': outputs}
        if provenance is not None:
            value['provenance'] = provenance
        if production_input_state(root) != inputs or _production_output_state(build_dir) != outputs:
            raise ValueError('Build inputs or produced outputs changed before receipt publication.')
        handle, name = tempfile.mkstemp(prefix='.build-receipt-', suffix='.tmp', dir=build_dir)
        temporary, write_error = Path(name), None
        try:
            with os.fdopen(handle, 'w', encoding='utf-8', newline='\n') as stream:
                json.dump(value, stream, ensure_ascii=True, sort_keys=True)
            os.replace(temporary, receipt)
        except BaseException as error:
            write_error = error
            raise
        finally:
            _cleanup_build(write_error, [('receipt_temporary', temporary, lambda: temporary.unlink(missing_ok=True))])
        _check_owned_marker(lock, lock_id, token)
        if (production_input_state(root) != inputs
                or _production_output_state(build_dir) != outputs):
            raise ValueError('Build inputs or outputs changed while publishing the receipt.')
        successful = True
        return 0
    except BaseException as error:
        primary = error
        raise
    finally:
        actions = [] if successful or not invalidate_receipt else [('receipt_invalidation', receipt, lambda: receipt.unlink(missing_ok=True))]
        actions += [('lock_stream_close', lock, lock_stream.close),
                    ('owned_lock_release', lock, lambda: _remove_owned_marker(lock, lock_id, token))]
        _cleanup_build(primary, actions)


def build_production(command: list[str], root: Path | None = None, runner=None) -> int:
    """Capture before the actual build and finalize only its successful new output.

    The installer calls this after npm ci. Root final verification uses the
    explicit --stage-parent path and a separate reviewed promotion; this legacy
    installer path writes root/build. No command stamps an existing build.
    """
    root = ROOT if root is None else root
    return _produce_build(command, root, root / 'build', runner)


def _tree_state(folder: Path) -> dict:
    if not folder.is_dir():
        raise ValueError('Expected an existing build directory.')
    result = {'.': _build_file_state(folder, False)}
    for path in sorted(folder.rglob('*')):
        value = os.lstat(path)
        if stat.S_ISREG(value.st_mode) and value.st_nlink != 1:
            raise ValueError('Build file hard-link aliases are not supported.')
        result[path.relative_to(folder).as_posix()] = _build_file_state(path)
    return result


def _content_state(state: dict) -> dict:
    # A directory's index allocation can change across copies (e.g. NTFS).
    # Only cross-copy comparisons use this projection. Both trees still have
    # their complete individual pins rechecked before promotion.
    result = {}
    for name, value in state.items():
        fields = ('kind', 'mtime_ns') if value['kind'] == 'directory' else ('kind', 'bytes', 'mtime_ns', 'sha256')
        result[name] = {key: value[key] for key in fields}
    return result


def _workspace(root: Path, workspace: Path, create: bool = True) -> Path:
    root, workspace = root.resolve(), workspace.absolute()
    if workspace != workspace.resolve() or not workspace.is_relative_to(root) or workspace == root:
        raise ValueError('Select a contained workspace directory without aliases.')
    relative = workspace.relative_to(root)
    if relative.parts[0].casefold() in ('build', 'src', 'public', 'scripts', 'iracing_backend', 'manual',
                                       'data', '.git', '.update', '.agents', 'runtime', 'node_modules'):
        raise ValueError('Build staging/backup cannot overlap source, active build or user data.')
    for path in (workspace, *workspace.parents):
        if path == root:
            break
        if path.exists() and (path.is_symlink() or getattr(path, 'is_junction', lambda: False)()):
            raise ValueError('Workspace aliases are not supported.')
    ancestor = workspace
    while not ancestor.exists():
        ancestor = ancestor.parent
    if ancestor.stat().st_dev != root.stat().st_dev:
        raise ValueError('Build staging and promotion require the same volume.')
    if create:
        workspace.mkdir(parents=True, exist_ok=True)
    elif not workspace.is_dir():
        raise ValueError('Reviewed workspace no longer exists.')
    return workspace


def _new_envelope(root: Path, workspace: Path, kind: str) -> dict:
    workspace = _workspace(root, workspace)
    envelope = workspace / ('production-' + kind + '-' + uuid.uuid4().hex)
    envelope.mkdir()  # exclusive; never reuse a foreign namespace
    output = envelope / 'output'
    owner = envelope / 'owner.json'
    try:
        output.mkdir()
        value = {'kind': kind, 'token': uuid.uuid4().hex, 'root': str(root.resolve()),
                 'envelope_id': list(_marker_directory_id(envelope)), 'output_id': list(_marker_directory_id(output))}
        with owner.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, sort_keys=True)
        return {'envelope': str(envelope), 'output': str(output), 'owner': value, 'owner_pin': _build_file_state(owner)}
    except BaseException as error:
        error.build_cleanup_debt = [{'operation': 'incomplete_envelope_ownership', 'path': str(envelope),
                                     'reason': 'Ownership could not be finalized; retaining the namespace.'}]
        raise


def _marker_directory_id(path: Path) -> tuple:
    value = os.lstat(path)
    if not stat.S_ISDIR(value.st_mode) or getattr(value, 'st_reparse_tag', 0):
        raise ValueError('Owned directory was substituted.')
    return value.st_dev, value.st_ino


def _verify_envelope(root: Path, descriptor: dict, output_present: bool = True) -> tuple[Path, Path]:
    envelope, output = Path(descriptor['envelope']), Path(descriptor['output'])
    _workspace(root, envelope.parent, False)
    if output != envelope / 'output' or descriptor['owner']['root'] != str(root.resolve()):
        raise ValueError('Stage belongs to a different source root.')
    if list(_marker_directory_id(envelope)) != descriptor['owner']['envelope_id']:
        raise ValueError('Staging envelope identity changed.')
    owner = envelope / 'owner.json'
    if (_build_file_state(owner) != descriptor['owner_pin']
            or json.loads(owner.read_text(encoding='utf-8')) != descriptor['owner']
            or (output_present and list(_marker_directory_id(output)) != descriptor['owner']['output_id'])):
        raise ValueError('Stage ownership or output identity changed.')
    if {p.name for p in envelope.iterdir()} - {'owner.json', 'output', 'candidate.json'}:
        raise ValueError('Foreign content appeared in the staging envelope.')
    return envelope, output


def _discard_envelope(root: Path, descriptor: dict) -> None:
    envelope, output = _verify_envelope(root, descriptor)
    _tree_state(output)  # refuse aliases before any recursive deletion
    shutil.rmtree(envelope)


def retained_asset_plan(root: Path, paths: list[str]) -> dict:
    active = _tree_state(root / 'build')
    rows = []
    for name in paths:
        normalized = app_update.validated_path(name)
        if normalized != name or not name.startswith('static/') or name.lower().endswith(('.html', '.json', '.sqlite3', '.db')):
            raise ValueError('Retain only explicitly selected immutable static program assets.')
        if name not in active or active[name]['kind'] != 'file':
            raise ValueError('Retained asset is missing or is not a file.')
        rows.append({'path': name, 'immutable': True, 'pin': active[name]})
    if len({r['path'].casefold() for r in rows}) != len(rows):
        raise ValueError('Retained asset aliases are ambiguous.')
    return {'format': 'iracing-retained-assets-v1', 'active': active, 'files': rows}


def stage_production_build(command: list[str], root: Path, workspace: Path, retained_plan: dict | None = None, runner=None) -> dict:
    """Explicit same-source BUILD_PATH build; never modifies/promotes active build."""
    root = root.resolve()
    active = _tree_state(root / 'build')
    plan = retained_plan or {'format': 'iracing-retained-assets-v1', 'active': active, 'files': []}
    if plan != retained_asset_plan(root, [row['path'] for row in plan['files']]):
        raise ValueError('Retained plan does not match exact current active pins.')
    owned = _new_envelope(root, workspace, 'stage')
    envelope, output = Path(owned['envelope']), Path(owned['output'])
    primary = None
    try:
        def finalize():
            _verify_envelope(root, owned)
            if _tree_state(root / 'build') != active:
                raise ValueError('Active build changed during staged compilation.')
            generated = _production_output_state(output)
            provenance = {name: {'kind': 'new'} for name in generated}
            for row in plan['files']:
                name = row['path'];source, target = root / 'build' / name, output / name
                if _build_file_state(source) != row['pin']:
                    raise ValueError('Pinned retained asset changed.')
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
                    copied = _build_file_state(target)
                    if any(copied[key] != row['pin'][key] for key in ('sha256', 'bytes', 'mtime_ns')):
                        raise ValueError('Retained asset copy does not match its plan.')
                    provenance[name] = {'kind': 'retained', 'source_pin': row['pin']}
                if _build_file_state(source) != row['pin']:
                    raise ValueError('Retained source changed during copying.')
            if _tree_state(root / 'build') != active:
                raise ValueError('Active build changed during retained capture.')
            return provenance
        environment = dict(os.environ, BUILD_PATH=str(output))
        code = _produce_build(command, root, output, runner, environment, finalize)
        if code:
            raise RuntimeError('Staged production build failed with exit ' + str(code))
        _verify_envelope(root, owned)
        if not build_is_current(root, output) or _tree_state(root / 'build') != active:
            raise ValueError('Staged build/input verification failed.')
        _stage_checks(root, output)
        candidate = dict(owned, format='iracing-staged-build-v1', inputs=production_input_state(root),
                         outputs=_tree_state(output), receipt=_build_file_state(output / BUILD_RECEIPT),
                         active=active, retained_plan=plan,
                         provenance=json.loads((output / BUILD_RECEIPT).read_text(encoding='utf-8'))['provenance'])
        with (envelope / 'candidate.json').open('x', encoding='utf-8') as stream:
            json.dump(candidate, stream, sort_keys=True)
        return candidate
    except BaseException as error:
        primary = error
        raise
    finally:
        if primary is not None:
            _cleanup_build(primary, [('owned_stage_cleanup', envelope, lambda: _discard_envelope(root, owned))])


def _stage_checks(root: Path, output: Path) -> dict:
    from make_share_copy import scan
    paths = _tree_state(output)
    if any(name != '.' and (Path(name).name.casefold() == 'agents.md' or
           any(part.casefold() in ('data', 'logs', 'backups', '.git', 'node_modules') for part in Path(name).parts)) for name in paths):
        raise ValueError('Private/runtime content is not a staged program asset.')
    hits = scan(output, {'Windows 사용자 이름': Path.home().name, 'source root': str(root)})
    if hits:
        raise ValueError('Staged privacy marker check failed: ' + str(hits))
    return {'resource_files': len(_production_output_state(output)), 'privacy_hits': []}


def stage_review_pins(root: Path, candidate: dict) -> dict:
    envelope, output = _verify_envelope(root, candidate)
    if (json.loads((envelope / 'candidate.json').read_text(encoding='utf-8')) != candidate
            or production_input_state(root) != candidate['inputs'] or _tree_state(output) != candidate['outputs']
            or _build_file_state(output / BUILD_RECEIPT) != candidate['receipt'] or not build_is_current(root, output)):
        raise ValueError('Reviewed stage, source or receipt changed.')
    receipt = json.loads((output / BUILD_RECEIPT).read_text(encoding='utf-8'))
    plan = candidate['retained_plan']
    if (candidate['format'] != 'iracing-staged-build-v1' or candidate['owner']['kind'] != 'stage'
            or _tree_state(root / 'build') != candidate['active']
            or plan != retained_asset_plan(root, [row['path'] for row in plan['files']])
            or plan['active'] != candidate['active'] or receipt.get('provenance') != candidate['provenance']
            or set(candidate['provenance']) != set(receipt['outputs'])):
        raise ValueError('Retained plan or produced provenance changed.')
    planned = {row['path']: row['pin'] for row in plan['files']}
    for name, origin in candidate['provenance'].items():
        if origin != {'kind': 'new'} and origin != {'kind': 'retained', 'source_pin': planned.get(name)}:
            raise ValueError('Output provenance is not bound to an approved retained asset.')
    return {'candidate': _build_file_state(envelope / 'candidate.json'), 'owner': candidate['owner_pin'],
            'receipt': candidate['receipt'], 'outputs': candidate['outputs'], 'inputs': candidate['inputs'],
            'checks': _stage_checks(root, output)}


def backup_active_build(root: Path, workspace: Path) -> dict:
    root = root.resolve();active = _tree_state(root / 'build');owned = _new_envelope(root, workspace, 'prior')
    envelope, output = Path(owned['envelope']), Path(owned['output'])
    primary = None
    try:
        shutil.copytree(root / 'build', output, dirs_exist_ok=True, copy_function=shutil.copy2)
        _verify_envelope(root, owned)
        state = _tree_state(output)
        if _tree_state(root / 'build') != active or _content_state(state) != _content_state(active):
            raise ValueError('Permanent prior backup verification failed.')
        result = dict(owned, format='iracing-permanent-build-backup-v1', active=active, outputs=state)
        with (envelope / 'candidate.json').open('x', encoding='utf-8') as stream:
            json.dump(result, stream, sort_keys=True)
        return result
    except BaseException as error:
        primary = error
        raise
    finally:
        if primary is not None:
            _cleanup_build(primary, [('owned_backup_cleanup', envelope, lambda: _discard_envelope(root, owned))])


def promote_staged_build(root: Path, candidate: dict, reviewed: dict, active_pins: dict, backup: dict) -> dict:
    """Separate reviewed same-volume adoption, with strict final-path precommit check."""
    import make_patch
    root = root.resolve();lock = root / PROMOTION_LOCK
    stream = lock.open('x', encoding='utf-8');lock_id = None;primary = None;result = None;token = uuid.uuid4().hex
    try:
        held = os.fstat(stream.fileno());lock_id = (held.st_dev, held.st_ino)
        stream.write(token);stream.flush()
        def verify_backup():
            envelope, directory = _verify_envelope(root, backup)
            if (backup['format'] != 'iracing-permanent-build-backup-v1' or backup['active'] != active_pins
                    or json.loads((envelope / 'candidate.json').read_text(encoding='utf-8')) != backup
                    or _tree_state(directory) != backup['outputs']
                    or _content_state(backup['outputs']) != _content_state(active_pins)):
                raise ValueError('Permanent backup or its exact prior pins changed.')
        def precommit():
            _check_owned_marker(lock, lock_id, token)
            if ((root / BUILD_LOCK).exists() or _tree_state(root / 'build') != active_pins
                    or candidate['active'] != active_pins or stage_review_pins(root, candidate) != reviewed):
                raise ValueError('Promotion source/stage/active pins changed.')
            verify_backup()
        def postcommit():
            _check_owned_marker(lock, lock_id, token)
            envelope, _ = _verify_envelope(root, candidate, False)
            if (production_input_state(root) != candidate['inputs'] or _tree_state(root / 'build') != reviewed['outputs']
                    or _build_file_state(root / 'build' / BUILD_RECEIPT) != reviewed['receipt']
                    or _build_file_state(envelope / 'candidate.json') != reviewed['candidate']
                    or not build_is_current(root)):
                raise ValueError('Final-path strict currentness or reviewed output verification failed.')
            verify_backup()
            if _stage_checks(root, root / 'build') != reviewed['checks']:
                raise ValueError('Final staged resource/privacy checks changed.')
            for name, origin in candidate['provenance'].items():
                if origin['kind'] == 'retained':
                    actual = _build_file_state(root / 'build' / name)
                    if any(actual[key] != origin['source_pin'][key] for key in ('sha256', 'bytes', 'mtime_ns')):
                        raise ValueError('Promoted retained provenance changed.')
        staged = Path(candidate['output'])
        expected = {str(Path(name)): tuple(value[key] for key in ('device', 'inode', 'bytes', 'mtime_ns'))
                    for name, value in reviewed['outputs'].items()}
        debt = make_patch.publish_outputs([(staged, root / 'build')], verify=precommit, post_verify=postcommit,
                                          expected_states={staged: expected})
        result = {'committed': True, 'outputs': reviewed['outputs'], 'receipt': candidate['receipt'],
                  'backup': backup, 'provenance': candidate['provenance'], 'cleanup_debt': debt}
    except BaseException as error:
        primary = error
        raise
    finally:
        try:
            _cleanup_build(primary, [('promotion_stream_close', lock, stream.close),
                                     ('owned_promotion_lock_release', lock, lambda: _remove_owned_marker(lock, lock_id, token))])
        except BaseException as error:
            if result is None:
                raise
            result['cleanup_debt'] += getattr(error, 'build_cleanup_debt', [])
    return result


def build_is_current(root: Path | None = None, build_dir: Path | None = None) -> bool:
    """An authored build requires its successful before/after input binding.

    Extracted receiver fallback is handled separately by commands(), including
    receivers without Node or development tools; it never certifies a sender.
    """
    root = ROOT if root is None else root
    build_dir = BUILD_DIR if build_dir is None and root == ROOT else (build_dir or root / 'build')
    try:
        if (root / BUILD_LOCK).exists() or not (build_dir / 'index.html').is_file():
            return False
        receipt = build_dir / BUILD_RECEIPT
        if receipt.is_symlink() or getattr(receipt, 'is_junction', lambda: False)():
            return False
        if receipt.stat().st_size > 16 << 20:
            return False
        value = json.loads(receipt.read_text(encoding='utf-8'))
        with ThreadPoolExecutor(max_workers=4) as pool:
            return (value.get('format') == BUILD_RECEIPT_FORMAT and value.get('producer') == 'launch_app.build_production'
                    and isinstance(value.get('started_utc'), str) and isinstance(value.get('completed_utc'), str)
                    and value.get('inputs') == production_input_state(root, pool=pool)
                    and value.get('outputs') == _production_output_state(build_dir, pool=pool)
                    and not (root / BUILD_LOCK).exists())
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def commands(need_api: bool, need_ui: bool) -> dict[str, list[str]]:
    result = {}
    if need_api:
        missing = [name for name in ("fastapi", "uvicorn", "numpy", "yaml", "pydantic")
                   if importlib.util.find_spec(name) is None]
        if missing:
            raise RuntimeError("분석 서버 패키지가 없습니다: " + ", ".join(missing)
                               + "\n먼저 프로그램 폴더의 설치.bat을 실행하세요."
                               + f'\n현재 Python: {sys.executable}')
        result["backend"] = [sys.executable, str(ROOT / "iRacing_Backend" / "backend_api.py")]
    if need_ui:
        node = shutil.which("node")
        # A shared copy has no node_modules: its build is the screen even when an unzip tool that does not
        # keep file times makes src/ look newer, or when the receiver happens to have Node.js installed.
        dev_tools = (ROOT / "node_modules" / "react-scripts").is_dir()
        current = not USE_DEV_SERVER and dev_tools and build_is_current()
        if not USE_DEV_SERVER and (current or ((not node or not dev_tools) and (BUILD_DIR / "index.html").is_file())):
            if not current and dev_tools:
                print("화면 입력·빌드 기록을 확인할 수 없습니다. Node.js가 없어 기존 빌드를 사용합니다.", flush=True)
            result["frontend"] = [sys.executable, str(ROOT / "scripts" / "serve_ui.py")]
            return result
        if not node:
            raise RuntimeError("Node.js가 없습니다. Node.js LTS를 설치한 뒤 다시 실행하세요.")
        if not USE_DEV_SERVER:
            print("화면 빌드 기록이 없거나 오래되어 개발 서버로 실행합니다. python scripts/launch_app.py --build-production으로 운영 화면을 빌드하세요.", flush=True)
        start = ROOT / "node_modules" / "react-scripts" / "scripts" / "start.js"
        if not start.is_file():
            raise RuntimeError("화면 패키지가 없습니다. 프로젝트 폴더에서 최초 한 번 npm ci를 실행하세요.")
        result["frontend"] = [node, str(start)]
    return result


def install_packages() -> None:
    """What 설치.bat installs, for an update whose package lists changed. A failure is tried again at the next start.

    Raises when the server's own packages do not meet the new lists. The voice service can wait."""
    print("필요한 패키지가 바뀌어 설치합니다…", flush=True)
    backend = ROOT / "iRacing_Backend"
    result = subprocess.run([sys.executable, "-m", "pip", "install", "--prefer-binary",
                             "-r", str(backend / "requirements_core.txt"), "-r", str(backend / "requirements_voice.txt")],
                            cwd=ROOT, env={**os.environ, "PYYAML_FORCE_LIBYAML": "0"}, check=False)
    needed = packages_needed()
    if result.returncode:
        needed.parent.mkdir(exist_ok=True)
        needed.touch()
        # Without an index pip succeeds only when everything listed is installed already.
        met = subprocess.run([sys.executable, "-m", "pip", "install", "--no-index", "--quiet",
                              "-r", str(backend / "requirements_core.txt")], cwd=ROOT, check=False)
        if met.returncode:
            raise RuntimeError("새 버전에 필요한 패키지를 설치하지 못해 실행을 중단합니다."
                               "\n인터넷 연결을 확인하고 다시 실행하거나 설치.bat을 실행하세요.")
        print("음성 서비스 패키지를 설치하지 못했습니다. 다음 실행에서 다시 시도합니다.", flush=True)
    else:
        needed.unlink(missing_ok=True)


def packages_needed() -> Path:
    return app_update.work_dir(ROOT) / 'packages-needed'


def apply_update() -> None:
    """Copy a downloaded update over the program while none of it runs; a failure leaves it for the next start."""
    pending = app_update.read_pending(ROOT)
    applying = app_update.work_dir(ROOT) / 'applying'
    if not pending:
        if applying.exists():
            raise RuntimeError("중단된 업데이트 자료를 읽지 못했습니다. 다시 실행해도 같으면 새 폴더에 같은 버전을 다시 설치하세요.")
        if packages_needed().exists():
            install_packages()
        return
    log = lambda text: print(text, flush=True)
    try:
        if not pending.get("has_build") and not (ROOT / ".git").exists():
            import install_ui
            if not app_update.check_staged(ROOT, pending, log, every=True):
                return
            # Build in staging so a missing toolchain cannot leave a new API behind an old screen.
            tree = app_update.work_dir(ROOT) / "app"
            try:
                # Only this launcher builds here. A window closed during the build leaves its lock behind.
                (tree / BUILD_LOCK).unlink(missing_ok=True)
            except OSError:
                pass  # still held by a running build, which refuses this one below
            if install_ui.install(source_root=tree):
                if not app_update.revert(ROOT):
                    raise RuntimeError("중단된 업데이트의 화면을 다시 준비하지 못해 실행을 중단합니다.")
                print("새 화면을 준비하지 못해 업데이트를 보류합니다.", flush=True)
                return
        print("내려받은 업데이트를 적용합니다…", flush=True)
        result = app_update.apply_staged(ROOT, log=log, pending=pending)
    except OSError as error:
        if applying.exists():
            raise RuntimeError(f"업데이트가 끝나지 않아 실행을 중단합니다. 파일 잠금을 해제하고 다시 실행하세요. {error}") from error
        print(f"업데이트를 적용하지 못해 지금 버전으로 실행합니다. 다음 실행에서 다시 시도합니다. {error}", flush=True)
        return
    if not result:
        return
    print(f"{result['version']} 적용 완료 · 바뀐 파일 {result['files']:,}개", flush=True)
    if result["requirements_changed"] or packages_needed().exists():
        install_packages()
    if not result.get("has_build") and (ROOT / "node_modules" / "react-scripts").is_dir():
        # A source installation keeps its own dependencies and build record. The staged ones do not count here.
        import install_ui
        install_ui.install(source_root=ROOT)
    try:
        app_update.finish_staged(ROOT)
    except OSError as error:
        print(f"업데이트는 적용했지만 임시 파일을 정리하지 못했습니다. 다음 실행에서 다시 정리합니다. {error}", flush=True)


def stop_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        # Only process trees started by this launcher are stopped.
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _finish_console_shutdown(processes: dict[str, subprocess.Popen]) -> int:
    # On window close the UI may receive STATUS_CONTROL_C_EXIT before our
    # own handler runs. Do not taskkill an owned backend mid-lifespan.
    if os.name == 'nt' and 'backend' in processes:
        try:
            processes['backend'].wait(timeout=5)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass
    return 0


def run(startup_timeout: float, open_browser: bool) -> int:
    print("기존 실행 상태 확인 중…", flush=True)
    # On Windows a GET to an absent localhost service can wait for both IPv6
    # and IPv4 timeouts. Check both ports once before any expensive HTTP work.
    with ThreadPoolExecutor(max_workers=2) as pool:
        api_busy, ui_busy = pool.map(port_busy, (API_PORT, UI_PORT))
    api_running, ui_running = api_busy and api_ready(), ui_busy and ui_ready()
    if api_running:
        require_current_api()
    for port, busy, ready in ((API_PORT, api_busy, api_running), (UI_PORT, ui_busy, ui_running)):
        if busy and not ready:
            raise RuntimeError(f"{port}번 포트를 다른 프로그램이 사용 중이거나 서버가 아직 준비 중입니다."
                               "\n해당 프로그램을 확인하거나 잠시 후 다시 실행하세요.")
    if not api_running and not ui_running:
        apply_update()
    if (app_update.work_dir(ROOT) / 'applying').exists():
        raise RuntimeError("업데이트 복구가 필요합니다. 실행 중인 프로그램을 종료하고 다시 실행하세요.")
    if not ui_running:
        print("화면 파일 확인 중…", flush=True)
    launch_commands = commands(not api_running, not ui_running)
    processes: dict[str, subprocess.Popen] = {}
    logs = []
    try:
        LOG_DIR.mkdir(exist_ok=True)
        for name, command in launch_commands.items():
            env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
            if name == "backend":
                env.update({"PORT": str(API_PORT), app_update.RESTART_ENV: "1"})
            else:
                env.update({"PORT": str(UI_PORT), "HOST": "127.0.0.1", "BROWSER": "none"})
            log = (LOG_DIR / f"{name}.log").open("w", encoding="utf-8")
            logs.append(log)
            # Inherit the BAT console so closing that window also closes its children.
            processes[name] = subprocess.Popen(command, cwd=ROOT, env=env,
                                               stdout=log, stderr=subprocess.STDOUT,
                                               start_new_session=os.name != "nt")
            print(f"{'분석 서버' if name == 'backend' else '화면'} 시작 중…", flush=True)
        if api_running or ui_running:
            print("이미 실행 중인 서버는 그대로 사용합니다.", flush=True)
        deadline = time.monotonic() + startup_timeout
        while not (api_ready() and ui_ready()):
            for name, process in processes.items():
                code = process.poll()
                if os.name == 'nt' and name == 'frontend' and code == 0xC000013A:
                    return _finish_console_shutdown(processes)
                if code is not None:
                    raise RuntimeError(f"{name} 실행이 종료되었습니다. 로그를 확인하세요: {LOG_DIR / (name + '.log')}")
            if time.monotonic() >= deadline:
                raise RuntimeError(f"시작 대기 시간이 지났습니다. 로그를 확인하세요: {LOG_DIR}")
            time.sleep(.5)
        # Also bypass stale entry pages when reusing an older running server.
        entry_url = f"{UI_URL}/?launch={uuid.uuid4().hex}"
        print(f"\n준비 완료: {entry_url}", flush=True)
        if open_browser and not webbrowser.open(entry_url):
            print("브라우저에서 위 주소를 직접 열어주세요.", flush=True)
        if not processes:
            return 0
        print("이 창을 유지하세요. 종료하려면 Ctrl+C를 누르거나 이 창을 닫으세요.", flush=True)
        while True:
            for name, process in processes.items():
                code = process.poll()
                if code is None:
                    continue
                if os.name == 'nt' and name == 'frontend' and code == 0xC000013A:
                    return _finish_console_shutdown(processes)
                if name == "backend" and code == app_update.RESTART_EXIT:
                    print("\n업데이트를 적용하려고 다시 시작합니다…", flush=True)
                    return app_update.RESTART_EXIT
                raise RuntimeError(f"{name} 실행이 종료되었습니다. 로그: {LOG_DIR / (name + '.log')}")
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n이번에 시작한 서버를 종료합니다.", flush=True)
        return _finish_console_shutdown(processes)
    finally:
        for process in processes.values():
            stop_process(process)
        for log in logs:
            log.close()


def relaunch() -> int:
    """Start the (possibly updated) launcher again, without another browser tab: the open one reloads."""
    arguments = [argument for argument in sys.argv[1:] if argument != "--no-browser"] + ["--no-browser"]
    child = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "launch_app.py"), *arguments], cwd=ROOT)
    while True:
        try:
            return child.wait()
        except KeyboardInterrupt:
            continue                          # Ctrl+C reaches the new launcher too; it stops its own servers


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="iRacing 주행 코치 실행")
    parser.add_argument("--check", action="store_true", help="필수 프로그램만 확인하고 종료")
    parser.add_argument("--no-browser", action="store_true", help="브라우저 자동 열기 생략")
    parser.add_argument("--startup-timeout", type=float, default=120, help="시작 대기 시간(초)")
    parser.add_argument("--dev", action="store_true", help="빌드 대신 React 개발 서버로 화면 실행")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--build-production", action="store_true", help="운영 화면을 빌드하고 성공한 입력·출력 기록을 함께 만듭니다")
    modes.add_argument('--backup-active-build', type=Path, help='현재 운영 화면의 영구 백업을 만드는 작업 폴더')
    modes.add_argument('--review-stage', type=Path, help='별도 검토할 candidate.json의 정확한 핀 확인')
    modes.add_argument('--promote-build', type=Path, help='검토된 candidate/reviewed/active/backup 요청 JSON으로 별도 승격')
    parser.add_argument('--stage-parent', type=Path, help='BUILD_PATH로 사용할 별도 스테이징 작업 폴더; 자동 승격 없음')
    parser.add_argument('--retain-plan', type=Path, help='명시적으로 고른 불변 이전 자산의 핀 목록 JSON')
    parser.add_argument('--ticket-out', type=Path, help='메타데이터 결과를 UTF-8 JSON 새 파일로 저장')
    args = parser.parse_args()
    global USE_DEV_SERVER
    USE_DEV_SERVER = args.dev
    if os.name == "nt":
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    try:
        if args.ticket_out:
            _workspace(ROOT, args.ticket_out.parent)
        def load_ticket(path):
            return json.loads(path.read_text(encoding='utf-8-sig'))
        def emit_ticket(value):
            if args.ticket_out:
                with args.ticket_out.open('x', encoding='utf-8') as stream:
                    json.dump(value, stream, ensure_ascii=True, sort_keys=True)
            else:
                print(json.dumps(value, ensure_ascii=True, sort_keys=True))
            return 0
        if args.backup_active_build:
            return emit_ticket(backup_active_build(ROOT, args.backup_active_build))
        if args.review_stage:
            return emit_ticket(stage_review_pins(ROOT, load_ticket(args.review_stage)))
        if args.promote_build:
            request = load_ticket(args.promote_build)
            promoted = promote_staged_build(ROOT, request['candidate'], request['reviewed'], request['active'], request['backup'])
            try:
                return emit_ticket(promoted)
            except OSError as error:
                promoted['cleanup_debt'].append({'operation': 'committed_ticket_write', 'path': str(args.ticket_out), 'reason': str(error)})
                print(json.dumps(promoted, ensure_ascii=True, sort_keys=True))
                return 0
        if (args.stage_parent or args.retain_plan) and not args.build_production:
            raise ValueError('Staging requires --build-production.')
        if args.build_production:
            npm = shutil.which('npm.cmd' if sys.platform == 'win32' else 'npm')
            if not npm:
                raise RuntimeError('npm을 찾을 수 없습니다.')
            if args.stage_parent:
                plan = load_ticket(args.retain_plan) if args.retain_plan else None
                return emit_ticket(stage_production_build([npm, 'run', 'build'], ROOT, args.stage_parent, plan))
            if args.retain_plan or args.ticket_out:
                raise ValueError('Retained plans and metadata tickets require explicit staging.')
            return build_production([npm, 'run', 'build'])
        print("iRacing 주행 코치 실행 도우미", flush=True)
        if args.check:
            commands(True, True)
            print("Python·Node.js·필수 패키지 확인 완료.", flush=True)
            return 0
        code = run(args.startup_timeout, not args.no_browser)
        return relaunch() if code == app_update.RESTART_EXIT else code
    except (RuntimeError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"\n실행하지 못했습니다. {error}", file=sys.stderr, flush=True)
        for debt in getattr(error, 'build_cleanup_debt', []) + getattr(error, 'publication_recovery_debt', []):
            print('빌드·복구 확인 필요: ' + json.dumps(debt, ensure_ascii=True), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
