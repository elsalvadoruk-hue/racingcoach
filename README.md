<h1 align="center">iRacing 주행 코치</h1>

<p align="center"><strong>달린 기록을 살펴보고, 다음 주행에서 바꿀 한 가지를 찾으세요.</strong></p>

<p align="center">iRacing과 Le Mans Ultimate의 주행 기록을 분석하고<br>한국어 스포터·피트월·오버레이로 주행을 돕는 Windows 로컬 앱입니다.</p>

<p align="center"><a href="https://github.com/elsalvadoruk-hue/racingcoach/releases/latest"><strong>앱 다운로드</strong></a> &nbsp;·&nbsp; <a href="https://elsalvadoruk-hue.github.io/racingcoach/"><strong>매뉴얼 바로 읽기</strong></a> &nbsp;·&nbsp; <a href="https://elsalvadoruk-hue.github.io/racingcoach/download.html">HTML 매뉴얼 다운로드</a></p>

<p align="center"><sub>Windows x64 &nbsp; / &nbsp; iRacing · Le Mans Ultimate &nbsp; / &nbsp; 개인·비상업적 사용 무료</sub></p>

<p><img src="manual/img/readme-2.1.0-hero.png" alt="GT 레이스카와 텔레메트리 곡선을 표현한 앱 소개 이미지" width="100%"></p>

## 할 수 있는 일

| 주행 후 분석 | 주행 중 지원 | 연습과 셋업 |
| --- | --- | --- |
| 랩·코너별 시간 차이, 지도·고스트·입력 그래프 | 한국어 스포터·피트월, 기본 / 짧은 무전 개별 선택 | 다음 주행의 연습 과제와 한 항목씩 바꾸는 셋업 A/B |
| 내 기록 / Garage61 기준 비교 | 세션별 코칭 오버레이와 별도 타이어 숫자·음성 안내 | 드라이버 리포트, 입력 성향, 체감·도전·주행 기록 |

- **음성 질문과 내 무전 버튼:** 마이크·키보드·휠 버튼으로 연료·랩·경쟁차·코너를 물어보세요. 로컬 인식은 별도 인식기를 설치해 사용하며, 다른 앱이 활성화된 상태에서도 지정한 단축키를 사용할 수 있습니다.
- **개인 단어 매핑:** 무전 화면의 **음성 인식 옆 → 단어 매핑** 또는 **기록 → 로컬 음성 인식 기록 → 단어 매핑**에서 잘못 들은 표현을 고칩니다. 저장한 보정은 다음 질문부터 적용합니다.
- **주행 복기와 코칭:** 개인 주행에서 반복되는 제동·가속과 연속 코너의 결과를 비교합니다. iRacing에서는 추정 슬립과 같은 거리의 시간·속도·조작 변화를 함께 확인할 수 있습니다. 최적 슬립각이나 조작 효과를 보장하는 판정은 아닙니다.

화면과 자세한 사용법은 **[사용 매뉴얼](https://elsalvadoruk-hue.github.io/racingcoach/)**에서 확인하세요. 버전별 변경 내용은 **[Releases](https://github.com/elsalvadoruk-hue/racingcoach/releases)**와 **[패치노트](<패치 노트.txt>)**에 모았습니다.

## 설치와 첫 실행

**[처음 설치용 ZIP 바로 받기 (2.7.0)](https://github.com/elsalvadoruk-hue/racingcoach/releases/download/v2.7.0/racingcoach-setup-2.7.0.zip)**

1. 처음 설치용 ZIP을 받아 **새 폴더에 압축을 모두 풉니다.**
2. **설치.bat → 실행.bat** 순서로 실행합니다. 최초 패키지 설치에는 인터넷이 필요합니다.
3. **설정 → 업데이트 → 빠진 음성 받기**로 안내 음성을 받습니다. 처음에는 약 1.0GB이며 기존 사용자는 빠진 추가분만 받습니다.
4. 상단에서 게임을 선택하고 **설정 → 설치 설정**에서 주행 파일 폴더를 확인합니다.

화면 주소는 **http://localhost:24157**입니다. 평소에는 `실행.bat`만 실행하고, 함께 열린 실행 창은 유지하세요. 처음 설치용 ZIP에는 Python과 완성된 화면이 포함되어 **별도 Python·Node.js·PATH 설정이 필요 없습니다.**

| 다운로드 파일 | 용도 |
| --- | --- |
| **racingcoach-setup-*.zip** | **처음 설치용.** Python과 완성된 화면이 포함됩니다. |
| racingcoach-app-*.zip | 기존 앱 업데이트용. Python은 없습니다. 기존 사용자는 앱 안의 업데이트 기능을 사용하세요. |
| Source code (zip / tar.gz) | 개발용 소스. Python과 완성된 화면이 없어 Python·Node.js가 필요합니다. |

기존 앱은 **설정 → 업데이트 → 업데이트 받기 → 지금 다시 시작해서 적용**으로 갱신합니다. 기존 데이터 폴더는 유지하세요. 업데이트 뒤 **빠진 음성 받기**로 추가 안내 음성도 설치합니다. 자세한 이전·수동 설치 방법은 [설치 상세 안내](manual/설치-상세-안내.md)를 참고하세요.

## 지원 게임

| 기능 | iRacing | Le Mans Ultimate |
| --- | --- | --- |
| 주행 기록·랩·코너 분석 | IBT | DuckDB |
| 스포터·피트월 | 지원 | 게임에서 확인 가능한 항목 지원 |
| 로컬 음성 질문·개인 단어 매핑 | 별도 인식기 설치 후 지원 | 별도 인식기 설치 후 지원 |
| Google 음성 질문·AI 답변 | Google Cloud 연결 시 지원 | Google Cloud 연결 시 지원 |
| Garage61 기준 비교 | 지원 | 미지원 |
| 셋업 A/B 효과 비교 | 지원 | 미지원 |
| 추정 슬립 주행 표시·코칭 | 지원 | 미지원 |
| 추가 타이어 오버레이·음성 | GT3 11종·Porsche Cup 992.2 계기판 인식 | 공유 메모리 압력·표면 온도 |

iRacing의 **날씨 예보를 활용한 압력 추천·음성 안내는 게임 안 Weather(날씨) 패널의 오른쪽 예보 칸을 계속 띄워 두어야 합니다.** 타이어는 **bar·°C**로 표시하며 숫자 표시와 음성을 따로 선택합니다. [측정 조건과 안내 범위](manual/tire-voice.md)를 확인하세요.

Garage61은 내려받은 CSV를 가져오거나 본인 토큰으로 수집합니다. **조건에 맞는 데이터**와 **가장 빠른 데이터** 중 선택할 수 있으며, 가장 빠른 기록은 날씨·연료 등 조건이 다를 수 있습니다. [CSV 가져오기](https://elsalvadoruk-hue.github.io/racingcoach/#garage61-web-csv) · [수집 방식 안내](manual/garage61-collection.md)

## 비용과 데이터

- **기본 분석·고정 안내·로컬 인식:** Google 키 없이 사용합니다. 스포터와 자동 보고는 AI를 호출하지 않습니다.
- **선택 서비스:** Google 음성 인식·AI 답변·새 문장 합성은 본인 Google Cloud 사용료가 발생할 수 있습니다. Garage61 수집은 본인 토큰이 필요합니다.
- **게임 연결:** 주행 정보는 SDK로 읽습니다. 별도로 켠 iRacing 피트 음성 명령만 다음 피트 서비스를 변경합니다. 일반 질문이나 자동 코칭은 게임 설정을 바꾸지 않습니다.
- **개인 기록:** 기록·설정은 로컬 데이터 폴더에 보관합니다. 녹음 원음과 개인 질문·답변 음성은 디스크에 저장하지 않습니다.
- **문제 제보:** 기록 → 세션 로그에서 로그 ZIP을 받습니다. 자동 보내기는 전송 항목에 동의해 켰을 때 동작하며, 인식 문장·보정·개인 단어 매핑 등이 개선 자료에 포함됩니다. 원음·타이어 화면 이미지·개인 DB 전체는 포함하지 않습니다.

## 도움말과 변경 내역

- [화면으로 보는 사용 매뉴얼](https://elsalvadoruk-hue.github.io/racingcoach/) · [오프라인 HTML 다운로드](https://elsalvadoruk-hue.github.io/racingcoach/download.html)
- [버전별 변경 내역](https://github.com/elsalvadoruk-hue/racingcoach/releases) · [패치노트](<패치 노트.txt>)
- [음성 인식·단어 매핑](manual/radio-timing-recovery.md) · [슬립 주행 표시와 비교](manual/slip-angle-development.md)
- [설치 상세 안내](manual/설치-상세-안내.md) · [개발 안내](manual/개발-안내.md)
- [문의·문제 제보](https://github.com/elsalvadoruk-hue/racingcoach/issues)

## 저작권과 이용조건

**개인·비상업적 사용은 무료입니다.** 본인 사용을 위한 백업·로컬 수정·빌드를 허용합니다. 소스가 공개되어 있어도 MIT 등 자유 재배포 라이선스가 적용되는 것은 아닙니다.

프로그램·소스·문서·음성팩의 재배포·재업로드·판매 및 다른 제품에 포함하는 행위는 사전 서면 허락이 필요합니다. 소개할 때는 공식 저장소 링크를 공유해 주세요. 외부 라이브러리·폰트·지도·상표의 권리는 각 권리자에게 있습니다.

Copyright © 2026 iRacing 주행 코치 제작자. [전체 이용조건](LICENSE.md)
