# 주행 데이터 로딩 성능 진단과 집 PC 개선 작업 인계

작성일: 2026-10-23 (Asia/Seoul)

## 1. 요청과 현재 완료 범위

사용자 요청은 “데이터 불러오는 게 느리니 검증하고 개선 가능한지 확인만, 코드 수정은 하지 말 것”이었으며, 이후 집에서 개선 작업을 이어가기 위한 Markdown 정리를 요청했습니다.

이번에 완료한 것은 코드 경로 검토, 실제 IBT의 격리된 성능 측정, 병목 확인과 이 문서 작성입니다. 제품 코드 수정·최적화 구현·앱 재시작·Git commit/push·태그·릴리스는 하지 않았습니다. 아래 개선안은 아직 구현하거나 효과를 검증하지 않은 후보입니다.

**결론: 파일 읽기보다 전체 랩의 차 거동 비교가 주된 병목입니다. 계산 최적화와 선택 화면의 대기 구조 개선 여지가 있습니다.**

## 2. 측정한 코드와 입력

- 작업 폴더: `C:\racing`
- 브랜치: `feature/analysis-2.1.0`
- HEAD: `d8861e087489686503f42324cbd618ee7cc67f42`
- 코드의 `APP_VERSION`: `2.0.3`
- 실행 Python: 시스템 Python 3.14 계열. 집 PC의 내장 Python·CPU·디스크 환경에서는 시간이 달라질 수 있습니다.
- **미커밋 변경과 새 파일이 다수 있는 상태입니다. HEAD만으로 측정 코드를 재현할 수 없습니다.** 집 PC에서 현재 파일을 확인하고 그 코드로 기준 시간을 먼저 측정하세요. 사용자·다른 에이전트의 기존 작업을 덮어쓰거나 되돌리지 마세요.

실제 입력은 스크린샷의 선택 항목과 일치하는 다음 파일입니다.

```text
bmwm4gt3_adelaide 2026-07-25 18-22-59.ibt
```

| 항목 | 확인값 |
| --- | --- |
| 로컬 위치 | `<USERPROFILE>\OneDrive\문서\iRacing\telemetry\` 아래 |
| 크기 | 695,607,281 bytes, 약 696MB |
| 감지된 전체 랩 | 129 |
| 현재 파서가 유효로 분류한 랩 | 108 |
| 분석 그리드 | 1,608 points |
| 분석 모드 | `ENDURANCE` |

유효 랩 수는 현재 앱 파서의 분류 결과입니다. 게임의 공식 유효성 판정을 별도로 검증한 것은 아닙니다. 원본 IBT를 문서나 Git에 포함하지 않았습니다. 집에 같은 파일이 없으면 다른 기록으로 측정하고 입력 차이를 명시하세요.

## 3. 실제 측정 결과

네트워크 연결을 차단한 별도 Python 프로세스에서 실제 IBT를 읽었습니다. 개인 DB·기록·코너 정의 등은 임시 경로로 격리했고, 임시 폴더 밖 파일 쓰기 및 개인 키·토큰 읽기를 차단하는 감사 훅을 사용했습니다. 서버 lifespan이나 SDK 연결을 시작하지 않았습니다. 원본 IBT의 크기·mtime은 실행 전후 동일했습니다.

### 3-1. 시간 계측 실행

같은 프로세스에서 `IBTReader.parse()` → `TelemetryAnalyzer.analyze()` → `build_memory_snapshot()` → `analyze()` 재실행 순서로 측정했습니다. 함수별 시간 래퍼를 사용했으며 제품 파일은 변경하지 않았습니다.

| 작업 | 시간 | 의미 |
| --- | ---: | --- |
| 파일 읽기·랩 분리 | 1.094초 | `IBTReader.parse()` |
| 첫 분석 | 62.127초 | 프로세스 내부 분석 캐시가 없는 상태 |
| 분석 기록용 자료 준비 | 추가 6.093초 | `build_memory_snapshot()` |
| 같은 객체로 분석 재실행 | 7.589초 | 읽은 데이터와 기존 캐시 재사용 |

첫 읽기·분석·기록용 자료 준비의 합은 약 69.3초입니다. 자동 기준 검색, workspace 비교 응답 조립, HTTP 전달, React 렌더링 등을 모두 측정한 값은 아닙니다. 재실행 7.589초에는 snapshot 재생성이 포함되지 않습니다. 운영체제의 디스크 캐시를 비우지는 않았으므로 “물리 디스크가 완전히 차가운 첫 로딩” 시간으로 해석하지 마세요.

첫 분석 62.127초 내부의 주요 시간은 다음과 같습니다.

| 함수/작업 | 시간 | 호출 수 |
| --- | ---: | ---: |
| `analyze_handling` | 53.4249초 | 1 |
| `_repetition_analysis` | 5.0803초 | 1 |
| `_corner_consistency` | 2.0057초 | 1 |
| `_select_laps` | 0.7072초 | 1 |
| `racing_line_context` | 4.0222초 | 114 |
| `_corner_analysis` | 58.6916초 | 114 |

**위 함수 시간은 하위 호출을 포함하므로 모두 합산하면 안 됩니다.** 예를 들어 `_corner_analysis`에는 거동 분석과 주행선 계산이 포함됩니다. 거동 분석 하나가 첫 분석의 약 86%를 차지했습니다.

snapshot에서는 `_memory_corner_metrics()`가 5.5327초 걸렸고 `_corner_analysis()`를 108회 호출했습니다. 이 안의 `racing_line_context()`는 4.3326초였습니다. 이미 분석한 랩 쌍의 상세 계산이 다시 수행되는 경로입니다.

재실행에서는 무거운 `analyze_handling()`을 다시 실행하지 않았습니다. `_handling_analysis()` 115회 호출의 합계는 약 0.0053초였습니다. **기존 거동 캐시는 실제로 효과가 있으므로 “캐시가 없다”는 진단은 틀립니다.** 다만 반복성 분석 약 5.0964초와 주행선 계산은 계속 발생했습니다.

### 3-2. 거동 분석 내부 프로파일

새 격리 프로세스에서 같은 파일로 추가 실행하고 `analyze_handling()` 내부에 `cProfile`을 적용했습니다. 파일 읽기는 0.797초, 전체 첫 분석은 63.724초, 거동 분석은 58.063초였습니다. 프로파일러 계측 비용이 포함되어 있으므로 앞 실행과 단순 속도 비교를 하지 마세요.

프로파일 stdout에서 확인한 주요 값:

| 함수 | 호출 수 | 누적 시간 |
| --- | ---: | ---: |
| `classify_phase` | 3,763 | 50.534초 |
| `_reference_at` | 387,588 | 31.606초 |
| NumPy `interp` 래퍼 | 3,916,519 | 9.490초 |

이 시간들도 서로 포함 관계입니다. 전체 약 5,370만 함수 호출이 기록됐습니다. `_reference_at()`은 다른 랩의 관측 구간에서 q·속도·핸들·브레이크·스로틀·횡가속을 보간합니다. 각 코너/단계에서 각 대상 랩을 다른 랩들과 비교하므로 랩 수가 늘수록 랩 간 조합이 크게 늘어납니다.

### 3-3. 화면 진행률 해석

스크린샷의 `랩 반복성 보는 중`은 `backend_api.py`가 `_repetition_analysis()`를 부르기 전에 설정하는 단계입니다. 이번 실측에서 이 함수는 약 5초였고, 가장 큰 비용은 그보다 앞의 차 거동 비교였습니다.

`analysis_progress.py`의 퍼센트와 남은 시간은 경과 시간과 단계별 학습값으로 만든 추정입니다. 스크린샷의 `62% · 약 1분 남음` 자체를 실제 완료율·측정 시간으로 쓰지 마세요. 한 단계 표시 동안 이어서 실행되는 작업도 있으므로 표시만으로 특정 함수의 시간을 확정할 수 없습니다.

## 4. 개선 작업 시 볼 코드

줄 번호는 진단 당시 기준이며 함수명으로 다시 찾는 것이 안전합니다.

| 위치 | 확인할 동작 |
| --- | --- |
| `iRacing_Backend/handling.py:258` `_reference_at` | 동일 관측 구간의 여러 채널 보간, 배열 생성 |
| `iRacing_Backend/handling.py:275` `classify_phase` | 다른 랩들을 순회하며 기준값 생성·조건 일치·통계 계산 |
| `iRacing_Backend/handling.py:389` `analyze_handling` | 모든 유효 랩·코너·단계 준비 및 분류 |
| `iRacing_Backend/analysis_corners.py:237` `_corner_analysis` | 코너 근거 외에 phases·주행선·거동 결과까지 결합 |
| `iRacing_Backend/analysis_corners.py:523` `_repetition_analysis` | 최속 랩을 제외한 모든 유효 랩에 전체 `_corner_analysis` 실행 |
| `iRacing_Backend/analysis_corners.py:96` `_memory_corner_metrics` | 유효 랩 최대 200개에 전체 `_corner_analysis` 재실행 |
| `iRacing_Backend/racing_line.py:87` `racing_line_context` | 코너 밖 관측점마다 관측 구간 추출·투영·정렬 검사 |
| `iRacing_Backend/backend_api.py:1327` `TelemetryAnalyzer` | 파싱 객체에 연결된 grid·metrics·raw-lap·handling 캐시 |
| `iRacing_Backend/backend_api.py:3937` `load_analysis` | 분석 직후 snapshot을 항상 생성하는 흐름 |
| `iRacing_Backend/workspace_routes.py:179` 이후 | 요청 잠금과 session/comparison 처리 순서 |
| `src/desktop/SourcePicker.jsx` | 파일 선택 시 session 전체 분석 대기, 적용 시 comparison 요청 |

현재 `load_analysis()`는 `persist_memory=False`여도 `build_memory_snapshot()`을 호출합니다. 단, snapshot에는 DB 저장 외에도 화면·유사 기록 조회 등에서 쓰는 정보가 있으므로 전체를 무조건 생략하면 안 됩니다. 소비 지점을 확인한 뒤 무거운 항목만 지연하거나 재사용하는 방식을 검토하세요.

## 5. 개선 후보와 권장 순서

### A. 차 거동 계산의 반복 연산 최적화

가장 큰 CPU 병목이므로 우선 검토합니다.

- `_reference_at()`의 구간 검색·유효 마스크·보간 좌표 계산을 채널 사이에 재사용할 수 있는지 확인합니다.
- 랩 간 비교를 작은 배열 단위로 묶거나 공통 계산을 미리 준비해 Python 반복과 임시 배열 생성을 줄이는 방안을 검토합니다.
- 구간의 단절·겹침·채널 결측 처리를 그대로 유지합니다. 관측되지 않은 영역을 새로 보간해 채우면 안 됩니다.
- 모든 랩을 한 번에 거대한 배열로 만드는 방식은 메모리 증가를 함께 측정합니다. 처리 단위를 나누는 방식을 우선 검토합니다.

**랩 수 제한, 표본 다운샘플링, 비교 조건 완화, 최소 기준 랩 수 축소, permutation 횟수 감소로 빠르게 만드는 것은 이번 성능 개선의 기본안이 아닙니다.** 먼저 같은 입력과 판정 규칙에서 연산 낭비를 줄이세요.

### B. 선택 화면과 전체 분석 완료 시점 분리

현재 파일을 고르는 과정에서 전체 분석을 기다립니다. 가벼운 파일/랩 정보로 선택 화면을 먼저 사용할 수 있게 하고, 무거운 거동 분석은 별도 진행 상태로 제공하는 구조를 검토합니다.

- 아직 계산되지 않은 거동·반복성 결과를 완료된 것처럼 보여 주지 않습니다.
- 파일/랩/기준을 바꾼 뒤 늦게 도착한 이전 결과가 현재 선택을 덮어쓰지 않도록 합니다.
- 창 닫기·빠른 파일 전환 때 이전 작업의 자원 사용과 대기열을 확인합니다. 현재 진행률 조회 정리가 서버 계산 취소를 뜻하지는 않습니다.
- 단순히 요청 잠금을 제거하지 않습니다. 연습·음성 컨텍스트가 마지막 확정 비교를 참조하는 기존 일관성을 지켜야 합니다.

이 후보는 체감 대기를 줄이는 구조 변경입니다. 전체 계산 시간 감소와 화면 사용 가능 시점 단축을 따로 보고하세요.

### C. 반복성·snapshot의 중복 코너 분석 줄이기

- 반복성은 주로 `issue_type`, `delta_s`, `evidence`를 소비합니다. 필요하지 않은 주행선·상세 결과를 매 랩에서 계산하지 않는 최소 경로를 검토합니다.
- snapshot이 소비하는 자료를 모두 확인한 뒤 동일 랩 쌍의 계산 결과를 재사용하거나 저장용 경로를 분리합니다.
- 전체 코너 결과를 캐시한다면 호출부의 공식 이름 부여 등 후속 변경 때문에 다른 요청 결과가 오염되지 않도록 복사/불변성을 설계합니다.
- 캐시 키에는 실제 계산 의존성을 반영합니다. 파일 변경, 알고리즘·설정 변경, 코너 정의 변경, 다른 기준 파일/랩을 구분하고 용량도 제한합니다.
- 기존 handling 캐시를 보존합니다. 이미 53초 수준의 재계산을 막고 있으므로 같은 기능을 중복해서 추가하지 않습니다.

현재 측정만으로 몇 초 또는 몇 배 빨라질지 보장할 수는 없습니다. 작은 변경 단위별로 개선 전후 시간을 다시 측정하세요.

## 6. 집 PC 작업 시작과 검증 기준

1. `AGENTS.md`, Git 상태, 실제 코드 파일을 확인합니다. 기존 미커밋 작업을 보존하고 큰 수정 전에는 바꿀 파일만 별도 백업합니다.
2. 같은 IBT와 같은 조건으로 집 PC의 기준 시간을 측정합니다. 다른 파일이라면 파일명·크기·랩 수·트랙·분석 모드를 기록합니다.
3. 제품 서버의 실제 요청과 격리된 계산 시간을 구분합니다. 개인 데이터를 쓰는 실서버 API에 진단 요청을 보내면 기록·인덱스가 갱신될 수 있습니다.
4. 독립 프로세스에서 임시 저장소를 설정한 뒤 `backend_api`를 import합니다. 아래 격리 항목을 확인합니다.
5. 먼저 병목 하나를 바꾸고, 성능과 결과 동등성을 확인한 뒤 다음 후보로 진행합니다.

격리 시 최소 확인 항목:

- `IRACING_DATA_DIR`, `IRACING_TUNER_DB_PATH`, `IRACING_VOICE_DB_PATH`, `IRACING_FILE_INDEX_PATH`, `IRACING_CORNER_DEFINITIONS_PATH`, `IRACING_HANDLING_HISTORY_PATH`, `IRACING_EXTERNAL_REFERENCE_DIR`를 임시 경로로 지정합니다. 관련 추가 저장소도 임시 data 폴더 아래인지 확인합니다.
- `IRACING_AI_ENABLED=0`, `GARAGE61_AUTO_COLLECT=0`, `IRACING_IMPORT_LEGACY=0`을 설정합니다.
- 개인 키·토큰을 읽거나 복사하지 않습니다. 임시 `settings.json`에 합성 `gcp_project_id`를 넣어 `app_settings.project_id()`가 기존 키 파일로 fallback하지 않도록 합니다. 환경변수 `GCP_PROJECT_ID`만 지정하는 것으로 이 fallback이 차단되지는 않았습니다.
- 테스트에서 네트워크·SDK 연결·자동 업로드를 시작하지 않습니다. 라이브 서버 lifespan을 시작하지 않는 함수 단위 측정을 우선합니다.

결과 동등성 확인 대상:

- 유효/무효 랩 분류, 대상·기준 랩 선택, 코너 정의와 시간 차이
- 거동의 이벤트 종류·지속 시간·분류 가능 범위·결측 사유·기준 랩 지원 수
- 조건 일치 마스크, 시간 지연 보정, q·baseline·spread·z와 연결 통계
- 반복성 결과와 저장용 코너 자료
- 끊긴 구간·겹친 관측·채널 결측의 `UNKNOWN` 처리
- 파일·기준 변경 및 캐시 무효화, 늦은 응답 방지

부동소수점 차이가 생기면 항목별 최대 오차와 판정 변화 여부를 설명하세요. 단순히 허용오차를 늘려 통과시키지 마세요. 주행선의 관측 경계·정렬 기준도 유지합니다.

성능은 최소한 다음을 나눠 측정합니다.

- 새 프로세스의 첫 읽기 / 첫 분석 / snapshot
- 같은 프로세스의 캐시 재사용 분석 / 기준 변경 분석
- UI를 분리한다면 랩 선택 가능 시점 / 전체 분석 완료 시점
- 짧은 기록과 긴 기록, 긴 트랙, 메모리 최대 사용량

핵심 관련 테스트부터 실행하고 변경 범위에 맞춰 회귀 범위를 넓힙니다. 기본 명령은 다음과 같습니다. 아래 명령은 이 문서 작성 과정에서 새로 실행한 것이 아닙니다.

```powershell
python -m unittest discover -s iRacing_Backend -p "test_*.py"
# scripts 폴더에서
python -m unittest test_launch_app test_make_patch
# 프로젝트 루트에서
$env:CI = 'true'
npm test -- --watchAll=false --runInBand
npm run build
```

`src/` 또는 `public/`를 수정하면 반드시 `npm run build`를 실행합니다. UI 주소는 `http://localhost:24157`로 유지합니다. 최적화 후 합성 PASS와 실제 IBT 결과 동등성, 실제 화면 응답성 확인을 따로 보고합니다.

## 7. 근거 보존과 한계

회사 PC의 원래 계측 JSON은 다음 임시 폴더에 있습니다. 집 PC에는 없을 수 있고 임시 파일은 정리될 수 있으므로 이 문서의 표를 인계 근거로 사용하되 새 환경에서 재측정하세요.

```text
<USERPROFILE>\AppData\Local\Temp\racing-load-audit-ycv86ubv\timings.json
<USERPROFILE>\AppData\Local\Temp\racing-load-audit-r7mh644j\timings.json
```

`cProfile`의 함수별 호출 수와 상세 표는 진단 세션 stdout에서 확인했습니다. 위 JSON에는 단계별 래퍼 시간만 저장되어 있으며 `cProfile` 상세 표는 들어 있지 않습니다.

이번에 검증하지 않은 것: 브라우저 전체 요청의 실제 대기 시간, 자동 기준 검색의 시간 비중, 다른 트랙/파일에 대한 일반화, 내장 Python에서의 시간, 최적화 후의 속도와 정확도. 사용자 앱이나 게임은 종료·재시작하지 않았습니다.

### 주요 파일 SHA256

진단 후 문서 작성 시점에 확인한 실제 파일 바이트의 해시입니다. 미커밋 변경이 포함됩니다. 집 PC에서 줄바꿈이 바뀌어도 해시는 달라질 수 있으며, 아래 파일들만으로 전체 작업 상태를 복원할 수는 없습니다.

```text
5135b7abc651f42e42e8711946b2509a94027667e3739032af42107a6924ce2e  iRacing_Backend/handling.py
d722dd299b8cf88b327056b74bfecb055ea6f2fdca6c95385ec645e90e736fec  iRacing_Backend/analysis_corners.py
cf43d494c4f15154daae009b0f978b161bcbd708e3dae8ecf3c3366d1aa51a62  iRacing_Backend/backend_api.py
98261345c6d0b63dafe961a82b0187571e4210ab516ca00d0395aa17669700dc  iRacing_Backend/workspace_routes.py
60715e4cea488e1b09c35ff9fb9586d349056a9f8a87cfb10ea92f8969609889  iRacing_Backend/racing_line.py
4b726df7a4cede26809a0b55455eac52ba44f754837f53477ddcd523d5942d48  iRacing_Backend/analysis_progress.py
0455973f8757d509035f312e2fed905499afd9cdb666004236df49718d146d7a  src/desktop/SourcePicker.jsx
```

Git 업로드·배포는 별도 명시 요청이 있을 때만 합니다. 이 문서를 작성하거나 집 PC의 개선 계획을 정리한 것이 push·태그·릴리스 승인으로 확대되지는 않습니다.
