"""Check staged files or all reachable Git history without printing secret values."""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PARTS = {'data', 'node_modules', '__pycache__', '.venv', 'backups', 'logs',
                   'artifacts', 'verification', 'share', 'tools', 'ui-lab', '.claude', '.vscode'}
FORBIDDEN_SUFFIXES = {'.mp3', '.wav', '.ogg', '.opus', '.m4a', '.flac', '.ibt', '.sqlite', '.sqlite3',
                      '.db', '.duckdb', '.wal', '.pem', '.p12', '.pfx', '.key', '.zip', '.log', '.pyc'}
FORBIDDEN_NAMES = {'gcp-key.json', 'garage61_api_token.txt', 'settings.json',
                   'data-location.txt', 'data-location.txt.old',
                   'credentials.json', 'token.json', 'id_rsa', 'id_ed25519'}
PATTERNS = {
    'private key': re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----'),
    'Google API key': re.compile(rb'AIza[0-9A-Za-z_-]{35}'),
    'GitHub token': re.compile(rb'(?:gh[pousr]_[0-9A-Za-z]{30,}|github_pat_[0-9A-Za-z_]{30,})'),
    'AWS access key': re.compile(rb'(?:AKIA|ASIA)[A-Z0-9]{16}'),
    'Slack token': re.compile(rb'xox[baprs]-[0-9A-Za-z-]{20,}'),
    'credential in URL': re.compile(rb'https?://[^\s/@:]+:[^\s/@]+@'),
    'service-account document': re.compile(rb'"type"\s*:\s*"service_account"'),
    'private Windows profile': re.compile(rb'[A-Za-z]:[\\/]+Users[\\/]+(?!Driver\b|Public\b|Default\b|User\b|YourName\b|someone\b|me\b|tester\b|test\b|<)[^\s\\/"\']+', re.I),
}
TEXT_SUFFIXES = {'.py', '.js', '.jsx', '.ts', '.tsx', '.json', '.md', '.txt', '.html', '.css',
                 '.svg', '.yml', '.yaml', '.bat', '.ps1', '.toml', '.ini', '.cfg', '.gs'}

# Only the exact stock clips may be added to Git.
BUNDLED_RADIO = {
    'iRacing_Backend/radio_fallbacks/damage_slower.ogg': 'e2e7b5a675797407eb447730c0d13f09b19c0cbf8857621d0c9e08dff3d18288',
    'iRacing_Backend/radio_fallbacks/damage_vmax.ogg': 'ebdc7f31775b56ec4d55e79f711de73e9428426262953f45a3fe6462632ad0e6',
    'iRacing_Backend/radio_fallbacks/damage_steer.ogg': '47f2fcd33afbb0499060fa44bede671ff7bf913df08e3d1ff2e6366e6d8518d5',
    'iRacing_Backend/radio_fallbacks/corner_over_one.ogg': '6d352b6922c7422bbda848b82b6191d4047db04f16fddfcd22de9ad355b11c3e',
    'iRacing_Backend/radio_fallbacks/fill_over_120.ogg': 'f6c74f72ef6ae827f04429eb7cbce63f414726460faa6ca8a5020d48ac776ad7',
    'iRacing_Backend/radio_fallbacks/fill_zero.ogg': 'e59897a37fef048f5d1936d2fba3355eccbdd9514d72284bb199fa375b5bce24',
    'iRacing_Backend/radio_fallbacks/fuel_under_five.ogg': '9522a49411ab10cfd617d4470bf1b2059a9550b0f1871c7b5205bc339038885a',
    'iRacing_Backend/radio_fallbacks/less_minute.ogg': '0f1677d94ceedbfd8ffcfb048428b50e7848baf1726104503b7736d63917d9f6',
    'iRacing_Backend/radio_fallbacks/less_minute_algieba.ogg': '2291f26889ec5239b5c599b2571b812276d420be5c2e252cfef79305f310710b',
    'iRacing_Backend/radio_fallbacks/less_minute_aoede.ogg': '59c3340ae57245876dd03c397dd44cecb3f6f163d2c4cb69965cde3fea4e802a',
    'iRacing_Backend/radio_fallbacks/less_minute_schedar.ogg': '609e898915cd0fbd43951547b8b23b8a555b06dee140d41bc2386a03a1cabb60',
    'iRacing_Backend/radio_fallbacks/one_lap_more.ogg': 'c36528363ab145767a27ed3e5f38359a1f0441e6ab6999c7f9abe9b4b9f88ee5',
    'iRacing_Backend/radio_fallbacks/over_three_faster.ogg': '93463306aba0fc6ef07e35dcc5b89ca8a36234f8b7e7f7dfcdf3e34daa4b893b',
    'iRacing_Backend/radio_fallbacks/over_three_slower.ogg': '08d0d0c69cf7cd91ae04afbac313d51aec8ba191fc3dfdeab66fd7cce2174893',
    'iRacing_Backend/radio_fallbacks/pit_over_ninety.ogg': 'b68aa7eb30855f7e7d0a897fb6e5719374fa7674f439d7ba5b3d0e2ab4b55c15',
    'iRacing_Backend/radio_fallbacks/pit_under_ten.ogg': '907805a8e8f01da461ca8dc51a668a5d3dcd06848c5eda5b9be6148c6c12dc55',
    'iRacing_Backend/radio_fallbacks/tires_high.ogg': '77d2d08f4694e4226c74e36a4713a69f6fe64e6295c7b8974921cd02b796f756',
    'iRacing_Backend/radio_fallbacks/tires_low.ogg': 'cbdba9249b56ad0fce756bc8c32164c7a69f6cde1f32c53eaa2f2d86fcb964c1',
}

FALLBACK_FOLDER = 'iRacing_Backend/radio_fallbacks/'


PUBLIC_REPOSITORY = b'elsalvadoruk-hue/racingcoach'
PUBLIC_MANUAL_URL = b'https://' + PUBLIC_REPOSITORY.split(b'/')[0] + b'.github.io/' + PUBLIC_REPOSITORY.split(b'/')[1] + b'/'


def private_asset(name: str) -> bool:
    """Never publish local models, old examples, settings or driving history, even in a voice pack."""
    path = name.replace('\\', '/').casefold()
    return (path.endswith('.onnx') or path.startswith('data/engineer/')
            or any(part in {'engineer-demo', 'engineer-models'}
                   or part.startswith(('personal-engineer', '.personal-engineer-')) for part in path.split('/')))


def forbidden_path(name: str) -> bool:
    path = Path(name)
    lowered = name.replace('\\', '/').lower().split('/')
    # Only clips approved by their exact bytes may live beside the built-in fallbacks.
    return ((lowered[0] in FORBIDDEN_PARTS)
            or '/'.join(lowered).startswith(FALLBACK_FOLDER.lower())
            or private_asset(name)
            or any(part in {'node_modules', '__pycache__', '.venv'} for part in lowered)
            or path.suffix.lower() in FORBIDDEN_SUFFIXES
            or path.name.lower() in FORBIDDEN_NAMES
            or (path.name.startswith('.env') and path.name != '.env.development'))


def findings(name: str, content: bytes, markers: list[bytes] = ()) -> list[str]:
    approved = BUNDLED_RADIO.get(name)
    bundled_clip = approved is not None and hashlib.sha256(content).hexdigest() == approved
    problems = ['forbidden path'] if not bundled_clip and forbidden_path(name) else []
    # Compare exact local identifiers in every format, including uncompressed binary metadata.
    # Known public project addresses are not private even when the owner contains a Windows user name.
    lower = content.lower().replace(PUBLIC_REPOSITORY, b'').replace(PUBLIC_MANUAL_URL, b'')
    if any(marker.lower() in lower for marker in markers if len(marker) >= 4):
        problems.append('local private identifier')
    if Path(name).suffix.lower() in TEXT_SUFFIXES or Path(name).name.startswith('.'):
        # Raster data in official SVG maps can randomly contain token-shaped base64 substrings.
        # Scan their decoded metadata for exact private markers, and scan the surrounding SVG text.
        def image(match):
            try:
                decoded = base64.b64decode(match[1])
                if any(marker.lower() in decoded.lower() for marker in markers if len(marker) >= 4):
                    problems.append('local private identifier in embedded image')
            except ValueError:
                problems.append('invalid embedded image')
            return b'data:image/verified;base64,OMITTED'
        text = re.sub(rb'data:image/(?:png|jpeg|webp);base64,([A-Za-z0-9+/=\r\n]+)', image, content)
        # This exact six-letter placeholder is the deliberately invalid key in the settings tests.
        placeholder = b'-----BEGIN ' + b'PRIVATE KEY-----\\nSECRET\\n-----END ' + b'PRIVATE KEY-----'
        text = text.replace(placeholder, b'SYNTHETIC_TEST_KEY')
        problems.extend(label for label, pattern in PATTERNS.items()
                        if (label != 'service-account document' or Path(name).suffix == '.json') and pattern.search(text))
    return problems


def local_markers(root: Path = ROOT) -> list[bytes]:
    # Read comparison values only into memory. Never print them or write them to a report.
    values = [Path.home().name, getpass.getuser(), str(root)]
    data = Path(os.environ.get('IRACING_DATA_DIR') or root / 'data')
    try:
        location = (root / 'data-location.txt').read_text(encoding='utf-8-sig').strip().splitlines()
        if location and not os.environ.get('IRACING_DATA_DIR'):
            data = Path(location[0])
    except OSError:
        pass
    values.append(str(data))
    keys = [root / 'iRacing_Backend/gcp-key.json', data / 'gcp-key.json']
    if os.environ.get('GOOGLE_APPLICATION_CREDENTIALS'):
        keys.append(Path(os.environ['GOOGLE_APPLICATION_CREDENTIALS']))
    for file in keys:
        try:
            key = json.loads(file.read_text(encoding='utf-8-sig'))
            values.extend(str(key.get(k) or '') for k in ('project_id', 'client_email', 'private_key_id', 'private_key'))
        except (OSError, ValueError):
            pass
    for file in [root / 'iRacing_Backend/garage61_api_token.txt', data / 'garage61_api_token.txt']:
        try:
            values.append(file.read_text(encoding='utf-8-sig').strip())
        except OSError:
            pass
    for name in ('GARAGE61_API_TOKEN', 'GOOGLE_API_KEY', 'GEMINI_API_KEY'):
        values.append(os.environ.get(name, ''))
    return [v.encode('utf-8') for v in set(values) if len(v) >= 4]


def git(*args: str, root: Path = ROOT) -> bytes:
    return subprocess.check_output(['git', '-C', str(root), *args], stderr=subprocess.PIPE)


# The pre-push hook scans all reachable commits. Pin the complete, previously
# reviewed set of 49 paths and SHA-256 hashes from 820772b. Never exempt the
# index, a changed set, or any content/identifier checks.
HISTORICAL_MEDIA = 'c2e19758241da021824d64d28e05b9300e531f26eda48b9b9a5c877e686ab954'


def audit(root: Path = ROOT, history: bool = False) -> dict:
    markers = local_markers(root)
    if history:
        # Check every unique tree path too: the same blob can appear under a forbidden filename.
        commits = git('rev-list', '--all', root=root).decode().splitlines()
        objects = set()
        for commit in commits:
            for line in git('ls-tree', '-rz', '--full-tree', commit, root=root).split(b'\0'):
                if line:
                    meta, name = line.split(b'\t', 1)
                    objects.add((meta.split()[2].decode(), name.decode('utf-8')))
    else:
        objects = set()
        for line in git('ls-files', '--stage', '-z', root=root).split(b'\0'):
            if line:
                meta, name = line.split(b'\t', 1)
                objects.add((meta.split()[1].decode(), name.decode('utf-8')))
    # One cat-file process keeps checks fast for the many official map assets.
    process = subprocess.Popen(['git', '-C', str(root), 'cat-file', '--batch'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    issues, scanned = [], 0
    seen = {}
    historical_media = []
    try:
        for oid, name in sorted(objects):
            if oid not in seen:
                process.stdin.write((oid+'\n').encode()); process.stdin.flush()
                header = process.stdout.readline().split()
                if len(header) != 3 or header[1] != b'blob':
                    raise RuntimeError('Unexpected Git object')
                content = process.stdout.read(int(header[2])); process.stdout.read(1)
                # Content rules depend on the suffix; cache bytes only for this small batch.
                seen[oid] = content
            if history and name.startswith('public/engineer-demo/'):
                historical_media.append((name, hashlib.sha256(seen[oid]).hexdigest()))
            for label in findings(name, seen[oid], markers):
                issues.append({'path': name, 'rule': label})
            scanned += 1
    finally:
        process.stdin.close(); process.stdout.close(); process.stderr.close(); process.wait()
    if historical_media:
        manifest = ''.join(f'{name} {sha}\n' for name, sha in sorted(historical_media))
        if hashlib.sha256(manifest.encode()).hexdigest() == HISTORICAL_MEDIA:
            issues = [issue for issue in issues if not (
                issue['rule'] == 'forbidden path' and issue['path'].startswith('public/engineer-demo/'))]
    return {'mode': 'history' if history else 'index', 'checked': scanned, 'findings': issues}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', action='store_true')
    parser.add_argument('--staged', action='store_true')
    args = parser.parse_args()
    result = audit(history=args.history)
    print(json.dumps(result, ensure_ascii=True))
    return int(bool(result['findings']))


if __name__ == '__main__':
    raise SystemExit(main())
