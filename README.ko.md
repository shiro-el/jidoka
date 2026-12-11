# jidoka

Read this in [English](README.md).

`jidoka`는 단일 **산업공학(IE) 연구실 스킬(`ie-lab`)**과 외부 의존성 없는 얇은 Python 3.11+ 텔레메트리 적재 CLI(`~/.jidoka/sessions.db`)를 결합한 패키지입니다.

에이전트를 고정된 분석 스키마에 가두거나 모든 지표를 맹목적으로 돌리는 대신, `ie-lab`은 하나의 대화형 IE 연구실처럼 동작합니다. 의뢰인의 의사결정·제약·현재 상황을 먼저 합의하고, 적응형 게이트를 거쳐 필요한 연구 트랙만 선택한 뒤, 저장소·git/CI·정규화 SQLite 텔레메트리를 대상으로 문제에 딱 맞는 Python/SQL 분석 코드를 직접 작성해 실행합니다.

## 아키텍처

### 1. 단일 연구실 스킬 (`skills/ie-lab/`)

`ie-lab`은 에이전트 워크플로, 코드베이스 아키텍처, CI/CD, 리뷰 공정, 팀 개발 전반의 소프트웨어 엔지니어링 연구 의뢰를 처리합니다.

- **2단 기어 적응형 접수 및 게이트:**
  - *Light Gear:* 가벼운 진단·탐색 의뢰를 위한 1라운드 대화형 Intake.
  - *Formal Gear:* 아키텍처·워크플로 재설계, 비가역 변경(DB/인증/배포), 대규모 감사, 실험/보정 의뢰에 적용되는 3단 게이트(`G1 Define` → `G2 Measure/As-Is` → `G3 Assumptions Walk-through`)와 명시적 합의.
- **근거 계층 (닫힌 7종 태그):** `[measured: <file>]`(아티팩트 인라인 결합 필수, 텔레메트리·git·CI), `[derived]`(측정값 기반 수식·솔버 도출), `[cited: <source>]`(교과서·문헌 인라인 인용), `[observed-in-repo]`(코드·설정·훅), `[user-reported]`, `[inferred]`/`[hypothesis]`. 텔레메트리 DB가 없어도 아키텍처·공정 연구를 진행할 수 있으며, 텔레메트리 수치 주장을 할 때만 양수 스코프 카운트가 포함된 구조적 MSA 증인(JSON)을 강제합니다.
- **5개 내부 연구 트랙 + 렌즈 색인 (1-hop `references/`):**
  - `Diagnose` — 병목·재작업·결함 원인 진단, K1~K5, MAST 14모드 파레토, L1~L4 처방
  - `Design` — Need→Req→TPM, 대안 ≥ 2, 범위 지정 DSM 중첩 분석, STPA/Bowtie, 3단계 위험 권한, 근거 우선 핸드오프
  - `Validate` — G3 가정 검토, 주입 결함 Clopper-Pearson 보정, 쌍대 McNemar 리플레이, 군집 인지 DOE, SimPy CRN
  - `Monitor` — 지연 기반 종단 추이 감시, 모델 구성 전환 주석, 정확한 안전 경계 위반 목록, G1 재접수 트리거
  - `Instrument` — 텔레메트리 초기화, 과금·단가 설정, 운영 맥락 작성, 미지원 하네스 탐색
  - `IE Lenses` (`references/ie-lenses.md`) — 선택적 증상→렌즈 색인(VOI·의사결정분석, 시스템 다이내믹스, 공학경제, FMECA, Markov/PERT, EWMA/CUSUM, 인간–자동화) 및 `[references].books_text_cache` / `books_dir` 기반 2-hop 원전 대조
- **직교 교차 경계 시스템 렌즈 (`references/boundary-systems.md`):** 다중 실행 계 결합 연구 시 선택 트랙과 병행 로드 — `Flow / Sharing / Fit` 의존성 지도, 이중 시계 VSM PCE(`PCE_auto` + `hold_time_staleness`), 운영적 USL($\alpha$-세금 vs $\beta$-세금), 다중 제어기 프로세스 모델 불일치(STPA 매트릭스 + MAST `FM-4`), 비-스칼라 거래-보유 비용 프론티어.

### 2. 얇은 데이터 계층 CLI (`jidoka`)

세션마다 다시 구현하기 번거롭고 함정이 많은 데이터 수집·정규화 계층만 CLI가 책임집니다.

| 명령 | 역할 |
|---|---|
| `jidoka ingest` | Claude Code, Codex, Antigravity, T3 로그·승인/디스패치 대기, 자동 감지된 로컬 git 증분 보강, 옵트인 GitHub PR/CI 동기화(`--github` / `[telemetry.github].repos`)를 `~/.jidoka/sessions.db`와 정규 뷰(`v_canonical_*`)에 증분 적재 |
| `jidoka path` | `~/.jidoka` 홈, DB 경로 및 `last_sync` 최신 동기화 시각 출력 |
| `jidoka sql "<query>"` | `~/.jidoka/sessions.db`에 대한 읽기 전용 SQL 실행 |
| `jidoka quota` | Claude·Codex·Antigravity 실시간 구독 잔여량과 리셋 시각을 수집해 `quota_snapshot`에 저장 및 조회 |
| `jidoka allocate` | OR-Tools(`--extra opt`) 기반 모델·교차 벤더 리뷰어 배분: 모드 A 배치 배정(CP-SAT) + 모드 B 리셋 구간별 페이싱(LP) |
| `jidoka config` | 병합된 운영자 설정 및 정성적 맥락(`operator.md`, `context.md`) 검증·출력 |
| `jidoka workspace` / `jidoka init` | 프로젝트 연구 워크스페이스 조회 또는 `--in-repo` 옵트인 |
| `jidoka validate-study <dir>` | 스터디 디렉토리 무상태 계약 검증(`[measured: <file>]`·`[cited: <source>]` 아티팩트/문헌 결합, 닫힌 7종 근거 태그, 구조적 텔레메트리 MSA 증인, Formal Gear 구조) |
| `jidoka install-skills` / `validate-skills` | Agent Skills 설치(`~/.agents/skills`, `~/.claude/skills`) 및 정적 경계·심볼 패리티 검증 |

## 설치

Python 3.11 이상이 필요합니다. 코어 CLI는 Python 표준 라이브러리만 사용합니다.

```bash
uv pip install -e .
```

에이전트가 즉석 통계(`stats`), 이산 사건 시뮬레이션(`sim`), 제약·최적화(`opt`) 스크립트를 실행하거나 로컬 테스트(`dev`)를 돌릴 때 선택 의존성을 함께 설치할 수 있습니다.

```bash
uv sync --extra dev --extra stats --extra sim --extra opt
```

### `ie-lab` 스킬 설치

```bash
jidoka install-skills --dry-run
jidoka install-skills
```

심볼릭 링크 대신 복사본을 쓰려면 `--copy`, 설치 경로를 지정하려면 `--target <dir>`을 전달합니다. `.claude-plugin/plugin.json`을 통해 Claude Code 플러그인으로도 바로 로드할 수 있습니다.

## 저장 구조 (`~/.jidoka/`)

모든 상태는 `~/.jidoka/` 아래에 통합 저장됩니다(`JIDOKA_HOME` 환경변수로 재정의 가능). 저장소별 덮어쓰기가 필요하면 `<repo>/.jidoka/`를 사용합니다.

```text
~/.jidoka/
  config.toml                  # 운영자 소유 과금·단가·텔레메트리·스케줄 설정
  operator.md                  # 운영자 정성적 맥락
  sessions.db (+ raw.db)       # 멀티 벤더 정규화 텔레메트리 및 정규 뷰
  projects/<repo-slug>/
    context.md                 # 저장소 운영 맥락
    studies/<YYYY-MM-DD>-<slug>/
      charter.md               # Intake Packet, G1/G2 합의, 라우팅 및 미선택 트랙 사유
      assumptions.md           # G3 가정 문서 및 walk-through 로그
      ...                      # 의뢰별 Python/SQL 스크립트 및 최종 산출물
```

## 빠른 시작

```bash
# 1. 로컬 에이전트 로그를 ~/.jidoka/sessions.db에 적재
jidoka ingest

# 2. 선택: git diff 분류 및 GitHub 메타데이터 보강
jidoka ingest --git /path/to/repo --github-jobs jobs.json --github-prs prs.json

# 3. 읽기 전용 SQL로 정규 뷰 직접 조회
jidoka sql "SELECT source, count(*) FROM v_canonical_run WHERE is_bot = 0 GROUP BY source"

# 4. 코딩 에이전트에서 $ie-lab을 호출해 해결하려는 엔지니어링 문제나 의사결정을 의뢰
```

## 개발 및 검증

```bash
uv run pytest
uv run ruff check src tests
uv run jidoka validate-skills .
```
