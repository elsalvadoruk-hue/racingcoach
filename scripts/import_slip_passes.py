"""Convert a finished IBT into observable corner passes and replay the worker.

python scripts/import_slip_passes.py --ibt drive.ibt --capture source.jsonl --out new-folder
The optional capture supplies matched occurrence time. Without it, measurements
are still reported but no timestamp or history rows are invented. No SDK access.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import hashlib
import html
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'iRacing_Backend'))
from analysis_laps import LapAnalysis
from analysis_config import DEFAULT_GRID_POINTS
from slip_corner_detection import detect_corners
from ibt_reader import IBTReader
from slip_capture_anchor import MAX_BYTES as MAX_CAPTURE_BYTES, capture_anchor
from slip_events import build_feedback
from slip_pass_adapter import build_passes
from replay_slip_pipeline import replay

MAX_IBT_BYTES = 512 * 1024 * 1024
MAX_LAPS = 100


class OfflineGrid(LapAnalysis):
    """Existing distance grid, with no app routes, stores, or settings."""
    def __init__(self, telemetry):
        self.telemetry = telemetry
        self.channels = telemetry.channels
        self.track_length_m = float(telemetry.metadata.get('track_length_m') or 0)
        self.grid_points = min(25000, max(500, DEFAULT_GRID_POINTS, int(math.ceil(self.track_length_m / 2)) + 1))
        self._grid_cache, self._grid_ids = {}, {}


def inspect_telemetry(telemetry, capture=None):
    length = telemetry.metadata.get('track_length_m')
    if not isinstance(length, (float, int)) or not math.isfinite(length) or length <= 0:
        raise ValueError('Track length is unavailable')
    if len(telemetry.laps) > MAX_LAPS:
        raise ValueError('At most 100 laps can be imported at once')
    anchor = (capture_anchor(telemetry, capture) if capture else
              dict(occurrence_offset_s=None, session_key=None, session_start_s=None,
                   session_end_s=None, identity_quality='UNAVAILABLE', matched_rows=0,
                   reason_codes=['OCCURRENCE_TIME_UNAVAILABLE']))
    grid = OfflineGrid(telemetry)
    valid = [lap for lap in telemetry.laps if lap.valid and lap.complete]
    candidates = valid or telemetry.laps
    selected = (min(valid, key=lambda lap: lap.lap_time_s or math.inf) if valid else
                max(candidates, key=lambda lap: lap.end_idx-lap.start_idx, default=None))
    corners = detect_corners(grid._lap_grid(selected), length) if selected else []
    truncated = len(corners) > 64
    corners = corners[:64]
    result = build_passes(telemetry, corners,
                          occurrence_offset_s=anchor['occurrence_offset_s'],
                          session_key=anchor['session_key'],
                          occurrence_range_s=(anchor['session_start_s'], anchor['session_end_s'])
                          if anchor['occurrence_offset_s'] is not None else None)
    if len(result['rows']) > 1800:
        raise ValueError('More than 1800 phase rows; use a smaller recording')
    result.update(version=1, replay_only=True, live_enabled=False, learning_eligible=False,
                  anchor=anchor, corners=corners,
                  corner_definition=dict(method='EXISTING_DETECTOR',
                      canonical_lap=selected.lap_number if valid else None,
                      provisional=not bool(valid), truncated=truncated,
                      labels='OBSERVED_SEGMENTS_NOT_OFFICIAL_TURN_NAMES'),
                  laps=[asdict(lap) for lap in telemetry.laps],
                  vehicle=telemetry.metadata.get('car_name'),
                  track=telemetry.metadata.get('track_name'),
                  track_config=telemetry.metadata.get('track_config'))
    result['reason_codes'] = sorted(set(result.get('reason_codes', []) + anchor['reason_codes'] +
                                      (['CORNER_LIMIT_REACHED'] if truncated else [])))
    result['feedback_replay'] = feedback_checks(result['rows'])
    return result


def feedback_checks(rows):
    """Both presentation routes, in replay time only; never turn preferences on."""
    ordered = sorted(rows, key=lambda row: row['start_s'])
    beginning = min((row['start_s'] for row in ordered), default=0)
    previous, counts = [], {'card': Counter(), 'border': Counter()}
    for row in ordered:
        for kind in counts:
            result = build_feedback(row, previous, epoch=1,
                                    exit_at=row['end_s']-beginning, kind=kind)
            counts[kind][result['status']] += 1
            for reason in result['reason_codes']:
                counts[kind][reason] += 1
        previous.append(row)
    return dict(requested_displays=['card', 'border'], replay_only=True,
                live_preferences_changed=False, results={k: dict(v) for k, v in counts.items()})


def display_number(value, suffix=''):
    return f'{value:.2f}{suffix}' if isinstance(value, (float, int)) and math.isfinite(value) else '관측 부족'


def render_report(report):
    esc = lambda value: html.escape(str(value), quote=True)
    labels = {'LAP_PARTIAL':'부분 랩', 'LAP_INVALID_OR_UNCONFIRMED':'유효 랩 미확인',
              'INCIDENT_INCREASE':'랩 중 인시던트 증가', 'DIRECTION_TRANSITION':'회전 방향 전환',
              'INCOMPLETE_COVERAGE':'관측 구간 부족', 'INCOMPLETE_PHASE':'단계 관측 부족',
              'OUTCOME_WINDOW_PARTIAL':'결과 창 일부 미기록', 'OUTCOME_WINDOW_MISSING':'결과 창 미기록',
              'OUTCOME_CLOCK_OR_DISTANCE_RESET':'결과 창 시각·거리 불연속',
              'OUTCOME_SAMPLE_GAP':'결과 창 표본 공백', 'TIME_GAP':'표본 공백',
              'ANCHOR_RANGE_EXCEEDED':'실제 수집 대조 범위 밖', 'LOW_SPEED':'저속 구간',
              'OFF_TRACK_OR_PIT':'노면 밖 또는 피트', 'REVERSE':'음수 전방속도',
              'NO_SUSTAINED_WINDOW':'0.3초 유지 피크 없음', 'DUPLICATE_LAP_SEGMENT':'동일 랩 번호 중복 구간',
              'OCCURRENCE_ANCHOR_MISSING':'발생 시각 대조 자료 없음',
              'LAP_CLOCK_OR_DISTANCE_RESET':'랩 시각·거리 불연속'}
    lines = []
    observed = [o for o in report['observations'] if o.get('summary', {}).get('sample_count', 0) >= 2]
    segments = {key: index+1 for index, key in enumerate(sorted(set(
        o.get('segment_start_idx', 0) for o in report['observations'])))}
    for observation in observed:
        summary = observation.get('summary') or {}
        peak = summary.get('peak') or {}
        label = {'entry':'진입', 'mid':'중간', 'exit':'탈출'}.get(peak.get('phase'), '—')
        reasons = [labels[r] for r in observation.get('reason_codes', []) if r in labels]
        lines.append('<tr>' + ''.join(f'<td>{esc(value)}</td>' for value in (
            f"{observation.get('lap')} / 기록 {segments[observation.get('segment_start_idx', 0)]}",
            '관측 '+str(observation.get('corner_id')),
            display_number(peak.get('value_deg'), '°'), label,
            display_number(summary.get('coverage', 0)*100, '%'),
            observation.get('row_count', 0), ', '.join(reasons) or '비교 자격 미확인')) + '</tr>')
    rows = report['rows']
    counts = Counter(row['validity'] for row in rows)
    anchor_label = {'CONDITIONAL_CAPTURE_MATCH':'실제 표본 일치 · 세션 식별자 조건부',
                    'VERIFIED_IDS':'표본과 세션 식별자 일치', 'UNAVAILABLE':'발생 시각 대조 불가'}.get(
                        report['anchor']['identity_quality'], '발생 시각 대조 불가')
    return f'''<!doctype html><html lang="ko"><meta charset="utf-8">
<link rel="icon" href="data:,">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>실제 주행 슬립 관측</title>
<style>body{{font:16px/1.65 system-ui,sans-serif;background:#101722;color:#eaf0f7;margin:0;padding:28px}}
main{{max-width:1320px;margin:auto}}h1{{font-size:28px}}.note{{background:#1d293b;padding:16px;border-radius:8px}}
.scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;font-size:14px}}th,td{{padding:10px;text-align:left;border-bottom:1px solid #344358;vertical-align:top}}th,td:not(:last-child){{white-space:nowrap}}td:last-child{{min-width:320px;font-size:12px}}a{{color:#91caff}}.muted{{color:#b6c5d8}}</style>
<main><h1>실제 주행 슬립 관측</h1><p>{esc(report.get('vehicle'))} · {esc(report.get('track'))} · {esc(report.get('track_config'))}</p>
<p class="note">뒤 슬립은 차량 형상을 사용한 모델 추정값입니다. 각도가 작다는 이유로 그립 여유나 조작 개선을 판정하지 않습니다.<br>
이번 결과는 저장된 기록의 사후 관측이며, 자동 HUD·무전·행동 추천은 비활성입니다.</p>
<p>검출 코너 {len(report.get('corners', []))}개 · 표본이 있는 구간 기록 {len(observed)}개 · 단계별 이력 {len(rows)}행<br>
유효 {counts['VALID']} / 잠정 {counts['PROVISIONAL']} / 무효 {counts['INVALID']} · 표본 부족으로 표에서 생략 {len(report['observations'])-len(observed)}개<br>
시각 대조 {report['anchor']['matched_rows']}표본 · {esc(anchor_label)}</p>
<p class="muted">관측 C 번호는 자동 검출한 구간 순서입니다. 공식 코너 이름이 아니며, 부분 랩에서 얻은 경계는 잠정입니다.
피크는 0.3초 동안 연속 유지된 값입니다. 관측 비율은 입력 지원 비율이며 학습 자격을 뜻하지 않습니다.
각 단계는 같은 코너 통과의 일부이므로 독립 주행 횟수로 합산하지 않습니다.</p>
<p class="note">공통 보류 사유: 속도 원점·차량 형상·타이어 이력과 교통·손상·주행선·안정성이 충분히 확인되지 않았습니다.
코너 경계도 자동 검출한 잠정값입니다. 카드와 테두리 모두 비교 자격을 확인하며, 자격이 부족한 기록은 안내로 보내지 않습니다.</p>
<div class="scroll"><table><thead><tr><th>랩 / 기록 구간</th><th>코너</th><th>뒤 슬립 피크</th><th>단계</th><th>관측 비율</th><th>단계 행</th><th>보류·제외 근거</th></tr></thead><tbody>{''.join(lines)}</tbody></table></div>
<p>상세 근거: <a href="report.json">전체 보고서</a> · <a href="passes.json">정규 통과 요약</a> · <a href="replay.json">작업자 재생 결과</a></p></main></html>'''


def file_identity(path):
    stat = path.stat()
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            digest.update(block)
    return dict(size=stat.st_size, mtime_ns=stat.st_mtime_ns, sha256=digest.hexdigest())


def import_recording(ibt, capture, out, save_history=False):
    ibt, out = Path(ibt), Path(out)
    capture = Path(capture) if capture else None
    if out.exists():
        raise ValueError('Output folder exists; choose a new folder')
    if ibt.stat().st_size > MAX_IBT_BYTES:
        raise ValueError('IBT exceeds the 512 MiB import limit')
    if capture and capture.stat().st_size > MAX_CAPTURE_BYTES:
        raise ValueError('Capture exceeds the 128 MiB import limit')
    originals = {str(path.resolve()): file_identity(path) for path in (ibt, capture) if path}
    telemetry = IBTReader(ibt).parse()
    report = inspect_telemetry(telemetry, capture)
    for path, expected in originals.items():
        if file_identity(Path(path)) != expected:
            raise ValueError('Input changed while reading; finish recording first')
    # The new output directory is the only persistence destination.
    out.mkdir(parents=True, exist_ok=False)
    replay_result = replay(report['rows'], out/'slip-history.json' if save_history else None)
    report['input_integrity'] = dict(ibt=originals[str(ibt.resolve())],
                                   capture=originals.get(str(capture.resolve())) if capture else None)
    for name, value in [('passes.json', dict(version=1, rows=report['rows'])),
                        ('report.json', report), ('replay.json', replay_result)]:
        with (out/name).open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
    (out/'index.html').write_text(render_report(report), encoding='utf-8')
    return dict(output=str(out.resolve()), observed_corners=len(report['observations']),
                phase_rows=len(report['rows']), live_enabled=False,
                worker_failure=replay_result['diagnostics']['failure'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ibt', type=Path, required=True)
    parser.add_argument('--capture', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--save-history', action='store_true', help='Save only inside the new output folder')
    args = parser.parse_args()
    try:
        print(json.dumps(import_recording(args.ibt, args.capture, args.out, args.save_history), ensure_ascii=False))
    except (ValueError, OSError) as error:
        parser.exit(2, f'{error}\n')


if __name__ == '__main__':
    main()
