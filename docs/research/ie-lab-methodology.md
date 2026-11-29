# IE / OR / SE 연구소의 의뢰 접수(Intake) → 방법론 라우팅 → 전달 모델

- 작성일: 2026-11-29 (1차: 웹 조사, 2차: 로컬 교재 원문 대조로 갱신)
- 목적: `jidoka` 스킬군(`ie-setup`, `ie-design`, `ie-audit`, `ie-watch`, `ie-experiment`) 재설계를 위한 설계 참조
- 조사 범위: INFORMS, IISE, 고전 OR 교재, 시뮬레이션 방법론, 품질/프로세스 개선(DMAIC·A3), 시스템공학/Design Science, 의사결정분석, 시스템 다이내믹스, 메서드 엔지니어링, BPM
- 근거 수준 표기
  - **[V]** 원문을 직접 읽고 확인. 교재 항목은 판본·장·절을 함께 적었고, 웹 자료는 URL로 확인한 것.
  - **[S]** 2차 자료(강의자료, 논문 인용)로만 확인.
  - **[K]** 원문을 열람하지 못해 기존 지식에 의존. 인용 전 원문 확인 필요.
  - **[합성]** 여러 출처를 묶은 저자의 제안. 출처가 규정한 표준이 아니며 설계 가설로 취급.
- 교재 원문 열람 방법: `/home/shiro/Documents/Github/shiro-el/study-notes/books/` 의 장별 PDF를 `pdftotext -layout`으로 추출해 해당 절만 읽음. 교재 약칭은 §6 참고문헌에 정의.

> 갱신 이력: 1차본에서 [S]/[K]였던 Hillier & Lieberman, Law, Montgomery(DMAIC) 항목을 교재 원문으로 [V] 승격했고, 원문과 달랐던 항목은 §1에서 "정정"으로 표시했습니다. 교재 본문 [V]는 로컬 PDF 기준이며 쪽수는 PDF 본문에 찍힌 쪽 표기를 따랐습니다.

---

## 1. 프레임워크별 분석

각 프레임워크를 같은 5개 질문으로 읽었습니다: (a) 문제 접수 (b) 목표·의사결정 (c) 제약 (d) As-Is (e) 방법론 라우팅.

### 1.1 INFORMS — Analytics Framework / CAP

- 출처
  - INFORMS Job Task Analysis (2024), INFORMS Analytics Framework — https://certifiedanalytics.org/informs-analytics-framework, https://info.informs.org/download-jta [V: 존재 확인, 본문은 미열람]
  - CAP Exam Blueprint 2024 Draft — https://certifiedanalytics.org/storage/app/media/CAP_Exam_Blueprint_2024_Draft.pdf [V]
  - CAP-Expert 블루프린트 — https://certifiedanalytics.org/cap-expert-exam-blueprint [V]
- 7개 도메인과 가중치 (2024 Draft, CAP-Expert) [V]:

| # | 도메인 | 가중치 |
|---|---|---|
| 1 | Business Problem Framing | 16% |
| 2 | Analytics Problem Framing | 17% |
| 3 | Data | 21% |
| 4 | Methodology Selection | 13% |
| 5 | Analytics/Model Development | 16% |
| 6 | Deployment | 10% |
| 7 | Lifecycle Management | 7% |

  - CAP-Pro는 수치가 다릅니다(앞 4개: 17/15/19/15%). 가중치는 블루프린트 버전마다 달라지므로 코드에 하드코딩하지 말아야 합니다. [V]
- 핵심 구조적 사실
  - **문제 프레이밍이 방법론 선택보다 앞선 두 개의 독립 도메인**입니다. Business Problem Framing(비즈니스 언어)과 Analytics Problem Framing(분석 언어로의 번역)이 분리되어 있고, Methodology Selection은 그 뒤 Data 다음에 옵니다. [V: 도메인 순서와 이름]
  - 문제 진술의 검증("validating the business and analytics problem statements")이 첫 도메인의 과업으로 명시되고, 마지막 도메인에도 문제 진술을 점검·갱신하는 과업이 있어 프레임이 닫힌 루프입니다. [V: 블루프린트 발췌]
  - 도메인별 세부 과업(이해관계자 식별, 가정·제약 문서화, 성공 기준·KPI 정의 등)은 [K]이며 JTA 원문 확인이 필요합니다.
- 라우팅: 방법론 선택은 Data 도메인(가용성·품질 평가) 이후에 수행됩니다. 즉 **데이터 가용성이 방법론 선택의 입력**입니다. [V: 순서]

### 1.2 IISE — Body of Knowledge / IE 정의

- 출처
  - IISE, *Industrial and Systems Engineering Body of Knowledge (ISEBoK)* — https://iise.org/iebok [V]
  - IISE의 IE 정의: "design, improvement and installation of integrated systems of people, materials, information, equipment and energy" [V: 학생회 페이지를 통한 인용, IISE 원문 미확인]
- 핵심 사실
  - ISEBoK는 14개 knowledge area로 구성되며 Work Design & Measurement, Operations Research & Analysis, System Design & Engineering 등을 포함합니다. [V]
  - IE 작업은 **신규 설계(design/installation)**와 **기존 개선(improvement)**으로 갈립니다. 신규 설계는 일부, 대부분은 기존 시스템 개선입니다. [S: Ohio Univ. 설명, https://ohio.edu/orgs/iie/industrial.html]
  - IISE는 INFORMS 같은 단계별 intake 프로세스를 규정하지 않습니다. 문제 해결 순서는 BoK가 아니라 하위 방법론(Work Design, OR, Quality, Simulation)에 위임됩니다. [K: ISEBoK 개요 열람 범위 내 판단]
- 시사점: **"설계 vs 개선"이라는 IE의 1차 분기**는 jidoka의 `ie-design`(사전 설계) vs `ie-audit`(사후 진단) 분리와 정확히 대응합니다.

### 1.3 고전 OR 연구 방법론 — Hillier & Lieberman (교재 원문 [V])

- 출처: **[HL11]** Hillier & Lieberman, *Introduction to Operations Research*, 11th ed., McGraw-Hill, 2021. **Ch. 2 "Overview of How Operations Research and Analytics Professionals Analyze Problems"**, §2.1–§2.9. (Taha, Winston은 열람하지 않음 [K].)
- **정정**: 1차본은 "Orientation → Problem definition → … 7단계"를 [S]로 적었으나, 이 판본 Ch. 2는 아래 **9개의 "usual (overlapping) phases"**를 제시합니다. [V: HL11 Ch.2 도입부, pp.15–16]
  1. Define the problem of interest → 2. Gather and organize relevant data → 3. Use descriptive analytics → 4. Use predictive analytics → 5. Formulate a mathematical model (prescriptive analytics 시작) → 6. Learn how to derive solutions from the model → 7. Test the model → 8. Prepare to apply the model → 9. Implementation.
  - 단계는 겹칩니다(overlapping). 순차 폼이 아니라는 점이 원문에 명시되어 있습니다. [V]
- **§2.1 Defining the Problem** [V: HL11 §2.1, pp.16–17]
  - 실무 문제는 "initially described … in a vague, imprecise way"이므로 첫 일은 "well-defined statement of the problem"을 만드는 것입니다.
  - 문제 정의에 포함되는 것을 원문이 열거합니다: **objectives, constraints on what can be done, interrelationships between the area to be studied and other areas of the organization, possible alternative courses of action, time limits for making a decision**.
  - "It is difficult to extract a 'right' answer from the 'wrong' problem!"
  - OR 팀은 **자문(advisory) 역할**이고 결정은 경영진(흔히 핵심 의사결정자 1인)이 합니다. 따라서 "identifying the 'right' problem from management's viewpoint"와 의사결정자의 지지 확보가 필수입니다.
  - 목적 설정: 먼저 **실제로 결정을 내리는 경영진을 식별**하고 그 사람의 생각을 파고들어야 합니다. 의사결정자를 처음부터 참여시키는 것은 구현 지지를 얻는 조건이기도 합니다.
  - 목적은 조직 전체 관점에서 서술하는 것이 이상적이나(부분 최적화 회피), 범위가 너무 일반적이면 분석이 다루기 어려우므로 "as specific as they can be while still encompassing the main goals of the decision maker"여야 합니다. 실제 기업은 장기 이익 극대화 대신 "satisfactory profits + 다른 목적들"을 택하는 경우가 많다고 서술합니다.
- **§2.2 Gathering and Organizing Relevant Data** [V: HL11 §2.2, pp.17–18]
  - 데이터는 "key prerequisite"이며 "complete enough and accurate enough to convey a valid representation of the problem"이어야 합니다.
  - 빅데이터 시대에는 데이터 부족이 아니라 **과잉**이 흔한 문제이며, 관련 부분을 찾아 조직해야 합니다. 부정확·불완전·형식 불량·중복 데이터는 피하기 어려우므로 data cleaning/wrangling이 필요하다고 합니다.
  - 세 분석 단계(descriptive·predictive·prescriptive)는 모두 데이터 가용성에 의해 구동됩니다.
- **§2.7 Testing the Model** [V: HL11 §2.7]: 첫 버전 모델에는 "inevitably" 결함이 있으며(누락된 요인·관계, 잘못 추정된 모수), 사용 전에 철저히 시험해야 합니다.
- **§2.8–§2.9** [V]: 반복 사용 모델은 모델·풀이 절차·운영 절차를 담은 문서화된 시스템으로 설치하고, 조건 변화에 따라 시스템을 수정하는 유지 프로세스를 포함합니다(§2.8). 연구의 이익은 구현 단계에서만 실현되므로(§2.9 "here, and only here, that the benefits of the study are reaped") OR 팀이 구현 개시에 참여해야 합니다.
- 라우팅: 이 장은 모델 유형 선택을 5단계(Formulate a mathematical model) 이후에 두며, 1–2단계(정의, 데이터)가 먼저입니다. **모델 선택은 문제 정의의 산출물이 아니라 후속 결정**이라는 1차본 판단은 순서 면에서 [V]로 확인됩니다. 다만 "모델 유형 결정을 명시적 라우팅 규칙으로 서술"한 부분은 원문에 없습니다.

### 1.4 시뮬레이션 — Law (교재 원문 [V]), Banks

- 출처
  - **[Law5]** Law, A. M., *Simulation Modeling and Analysis*, 5th ed., McGraw-Hill, 2015. **Ch. 1 §1.7 "Steps in a Sound Simulation Study"** (Fig. 1.46, pp.67–70), **Ch. 5 §5.1 "Introduction and Definitions"**, **§5.4.3 "Maintain a Written Assumptions Document and Perform a Structured Walk-Through"** (pp.258–259).
  - Law WSC 2025 튜토리얼 https://www.informs-sim.org/wsc25papers/inv124.pdf [V], WSC 2001 https://www.informs-sim.org/wsc01papers/004.PDF [V]
  - Banks et al., *Discrete-Event System Simulation*, 5th ed., 2010 [S: 12단계, 교재 미열람]
- **Law의 10단계** [V: Law5 §1.7, Fig. 1.46]. 원문은 "It may be necessary to go back to a previous step"라며 비엄격 순서임을 명시합니다.
  1. **Formulate the problem and plan the study** — (a) 문제는 관리자가 진술하나 "may not be stated correctly or in quantitative terms. An iterative process is often necessary." (b) 킥오프 회의에서 프로젝트 관리자·시뮬레이션 분석가·SME가 논의하는 6가지: **overall objectives, specific questions to be answered(모델 상세 수준을 정함), performance measures, scope of the model, system configurations to be modeled, time frame and required resources**. (c) 소프트웨어 선택.
  2. **Collect data and define a model** — 시스템 구조·운영 절차 수집("No single person or document is sufficient", 일부 사람은 부정확한 정보를 가짐, 절차가 공식화되지 않았을 수 있음), 모수·입력분포용 데이터 수집, **이를 written assumptions document에 기술**, 기존 시스템 성능 데이터를 검증용으로 수집(Step 6), 모델 상세 수준 결정(목적, 성과지표, 데이터 가용성, 신뢰성 우려, 컴퓨터 제약, SME 의견, 시간·비용 제약에 의존), 모델 요소와 시스템 요소가 1:1일 필요 없음, **simple model로 시작해 필요 시 정교화**.
  3. **Is the assumptions document valid?** — 관리자·분석가·SME 앞에서 **structured walk-through**. 효과: 가정의 정확성·완전성 확보, 구성원 간 상호작용, 모델 소유 의식, **프로그래밍 시작 전에 수행**해 대규모 재작업을 피함.
  4. Construct a computer program and verify. 5. Make pilot runs. 6. Is the programmed model valid? (기존 시스템 대비, SME 검토, 민감도 분석) 7. Design experiments. 8. Make production runs. 9. Analyze output data. 10. Document, present, and use results ("Results are used in decision-making process if they are both valid and credible").
- **Assumptions document** [V: Law5 §5.4.3]
  - 정의: 모든 모델 개념·가정·알고리즘·데이터 요약의 서면 문서. "Within DoD and elsewhere an assumptions document is better known as a conceptual model." 즉 **assumptions document = conceptual model**입니다(1차본의 "≠"는 정정: Law는 동일시하고, 문서가 개념 모델의 서면 구현임).
  - "An assumptions document is not an 'exact' description of how the system works, but rather a description of how it works **relative to the particular issues that the model is to address**."
  - 필수 구성(원문 열거): 프로젝트 목표·다룰 쟁점·모델 입력·성과지표를 담은 overview; 프로세스 흐름/배치 다이어그램; 하위 시스템별 불릿 서술과 상호작용; **단순화 가정과 그 이유**; **모델의 한계(limitations)**; 데이터 요약(평균·히스토그램, 상세 분석은 부록); **중요하거나 논쟁적인 정보의 출처**. 문서는 프로그램 작성의 "blueprint"가 될 만큼 상세해야 하며 분석가·SME·기술 관리자가 모두 읽을 수 있어야 합니다.
  - **Structured walk-through** 절차: 청중(SME·관리자) 앞에서 **불릿을 하나씩** 진행하되 방 안의 모두가 해당 불릿이 정확하고 상세 수준이 적절하다고 확신하기 전에는 다음으로 넘어가지 않음. 원격지 개최 권장, 문서는 사전 배포하되 **사전 배포가 walk-through를 대체하지 못함**, 핵심 프로젝트 구성원 전원 참석·적극 참여, "many model assumptions will be found to be incorrect or to be missing", 발견된 오류·누락은 **프로그래밍 시작 전에 수정**. Example 5.21: 19쪽 문서·약 160개 불릿(원문). DoD에서는 conceptual model validation이라고도 부름.
- **Validation의 정의** [V: Law5 §5.1]: "the process of determining whether a simulation model is an accurate representation of the system, **for the particular objectives of the study**" → 타당성은 목적 종속적. **Verification**은 "assumptions document가 컴퓨터 프로그램으로 올바르게 번역되었는가"(디버깅). **Credibility**는 관리자 등이 모델과 결과를 받아들이는 것이며 "a credible model is not necessarily valid, and vice versa."
- Banks 계열의 "정량적 문제 진술 공동 서명(joint sign-off)" [S]은 Law의 Step 1(b) 킥오프 합의 항목과 방향이 같으나, **공동 서명이라는 형식 자체는 Law 교재에 없습니다**(Law는 Step 3 walk-through를 게이트로 둠).
- 시사점: 코드·데이터를 만지기 전에 **서면 assumptions document + 이해관계자 walk-through**가 있어야 한다는 게이트가 가장 명시적으로 서술된 곳입니다. `ie-experiment` 입구 조건으로 직접 옮길 수 있습니다.

### 1.5 품질/프로세스 개선 — Montgomery(DMAIC, 교재 원문 [V]), TPS A3

- 출처
  - **[Mont8]** Montgomery, D. C., *Introduction to Statistical Quality Control*, 8th ed., Wiley (PDF 조판 표기 "Montgomery8e"). **Ch. 2 "The DMAIC Process"**, §2.1 Overview of DMAIC, §2.2 The Define Step, §2.3 The Measure Step, Fig. 2.1–2.3, Table 2.1.
  - Shook, J., *Managing to Learn*, LEI, 2008 서문 https://www.lean.org/wp-content/uploads/2021/01/managing-to-learn-foreward.pdf [V: 서문 발췌]
  - 이전에 사용한 Green Belt 교육자료(quantico.marines.mil)·CSU Pressbooks는 2차 자료로 남기되 아래 [V]가 우선합니다.
- **§2.1 Overview** [V: Mont8 §2.1]
  - DMAIC은 "structured problem-solving procedure", Six Sigma와 반드시 결합되지 않으며 린 프로젝트에도 사용 가능.
  - 단계 사이에 **tollgate**(팀이 관리자·프로세스 소유자에게 작업을 제시하는 검토)가 있고, 프로젝트가 궤도에 있는지 평가하며 기술 도구 사용 지침과 장애 해소 전략을 제공합니다.
  - Fig. 2.1의 Define 목표: 비즈니스 개선 기회를 식별·검증, **핵심 고객 요구사항 정의**, 프로세스 문서화(지도화), 프로젝트 헌장 수립·팀 구성. Measure 목표: 무엇을 측정할지 결정, 측정 데이터 수집 관리, **측정 시스템 개발·검증**, 시그마 수준 결정.
  - **DMADV/DFSS**: Ch. 2에는 DMADV라는 용어가 **없습니다**. "if a new product or service is required, then the Improve step of DMAIC actually becomes a Design step. In a Six Sigma organization, that probably means that a Design for Six Sigma (DFSS) effort is required (see Chapter 1)." [V: Mont8 §2.1] → 1차본의 "DMAIC vs DMADV" 라우팅은 이 교재에서는 "기존 프로세스 개선 = DMAIC, 신규 제품/서비스 = DFSS"로만 확인됩니다.
- **§2.2 The Define Step** [V: Mont8 §2.2, pp.50–52]
  - 목적: "identify the project opportunity and to verify or validate that it represents legitimate breakthrough potential". 프로젝트는 고객(VOC)과 비즈니스 모두에게 중요해야 하며, 프로세스 내 이해관계자와 하류 고객이 유용성에 동의해야 합니다.
  - **Project charter**: 보통 최대 2쪽. 내용 — 프로젝트 설명·범위, 시작일·예상 완료일, **주/부 성공 지표(primary and secondary metrics)와 그 지표가 사업부·전사 목표와 정렬되는 방식**, 고객 이익, 조직의 재무 이익, 마일스톤, 팀원과 역할, 추가 자원. **헌장 작성은 보통 2–4 영업일**이며 더 걸리면 "the scope of the project may be too big". 헌장은 프로젝트의 영향을 받는 **고객 CTQ**도 식별해야 합니다. Fig. 2.2 헌장 예시 구성: Business Case, Opportunity Statement, Goal Statement, Project Scope, Project Plan, Team.
  - 그래픽 도구: process map·flow chart, value stream map, **SIPOC**(Suppliers, Input, Process, Output, Customers의 5개 정의를 원문이 나열, Fig. 2.3 커피 서비스 예). SIPOC는 서비스·비제조 환경에서 "process thinking"을 돕는다고 서술.
  - **Define tollgate 7문항**(원문 그대로 요약): (1) **문제 진술이 원인이나 해결책이 아니라 증상(symptoms)에 초점을 두는가**, (2) 핵심 이해관계자가 모두 식별되었는가, (3) 가치 기회를 확인하는 증거는 무엇인가, (4) 범위가 너무 작지도 크지도 않은지 검증했는가, (5) SIPOC 또는 상위 수준 프로세스 맵이 완성되었는가, (6) 명백한 장애물을 무시하지 않았는가, (7) Measure 단계 행동계획이 합리적인가.
- **§2.3 The Measure Step** [V: Mont8 §2.3, pp.52–53]
  - 목적: 프로세스의 **현재 상태 평가**. KPIV/KPOV 목록을 Define에서 잠정 식별하고 Measure에서 완전히 정의·측정. 과거 기록은 불완전·기록 방식 변경·미보관 가능성이 있어 **관찰 연구(observational study)**로 현재 데이터를 수집해야 할 수 있음. 인간 요소가 많으면 **work sampling**. 서비스업에서는 측정 시스템 자체를 개발해야 할 수 있음.
  - **측정 시스템 능력 평가**(gauge R&R, Mont8 Ch. 8 참조)를 Measure에서 수행하고, 사이클타임을 value-added / non-value-added로 나눠 process cycle efficiency를 추정.
  - **Measure tollgate**: (1) 포괄적 프로세스 흐름도/VSM(대기열·WIP 위치와 대기시간 포함), (2) KPIV·KPOV 목록과 KPOV의 고객 만족/CTQ 연결, (3) **측정 시스템 능력 문서화**, (4) **데이터 수집 중 가정 기록**, (5) "데이터 출처", "어떻게 수집 대상을 정했나", "측정 시스템은 얼마나 타당한가", "데이터가 충분한가" 질문에 답할 수 있어야 함. Measure 종료 시 **헌장·목표·범위를 재검토**.
  - **정정**: 1차본의 [K] "operational definition은 Measure 도구" 판단은 이 교재에서 확인되지 않습니다. Ch. 2 텍스트에서 "operational definition"이라는 용어가 나오지 않으며, 대응 개념은 "KPIV/KPOV를 완전히 정의·측정"과 "측정 시스템 능력 문서화"입니다. [V: 부재 확인(전문 검색)]
- **A3** [V/K]: A3는 양식이 아니라 학습 사이클이며 문제 해결·합의 형성·멘토링을 겸함 [V: LEI 서문]. 양식 전체 항목과 Gemba 서술은 교재 미열람 [K].
- 시사점: As-Is 포착이 **측정 이전의 프로세스 지도(SIPOC·VSM)와 현장 관찰, 그리고 측정 시스템 신뢰성 검증**으로 정의된 곳은 품질 계열이 가장 구체적입니다. 또한 **Define tollgate (1)** "문제 진술은 증상에 초점, 원인·해결책이 아님"은 의뢰 문장에서 해결책을 미리 박은 요청(solution-in-the-request)을 걸러내는 직접적인 검사 문항입니다.

### 1.6 시스템 life cycle 표준 & Design Science Research (웹 자료)

- 출처
  - ISO/IEC/IEEE 15288:2023 *Systems and software engineering — System life cycle processes*, 2nd ed. 2023. 절 6.4.2 Stakeholder needs and requirements definition process [V: 절 번호·판본]
  - INCOSE, *Systems Engineering Handbook*, 5th ed., Wiley, 2023 [V: 판본·존재, 본문 미열람]. 4판(2015)은 §4.2에서 같은 프로세스를 다룸 [V]
  - Wieringa, R. J., *Design Science Methodology for Information Systems and Software Engineering*, Springer, 2014 — https://link.springer.com/10.1007/978-3-662-43839-8 [V]
  - Wieringa 튜토리얼 — https://foreman.virt.dacs.utwente.nl/~roelw/microtutorial.pdf [V: 존재]
- 15288 / INCOSE [V 판본, K 내용]
  - 요구정의 프로세스 군(이해관계자 요구, 시스템 요구, 아키텍처, 설계)이 **서로 다른 프로세스로 분리**되어 있습니다. 이해관계자 요구를 먼저 정의·합의하고 시스템 요구로 변환합니다. [V: 4개 프로세스군 구성]
  - 이해관계자 요구 프로세스의 일반적 활동: 이해관계자 식별, 요구 도출, 운용 개념(ConOps) 정의, 제약 식별, 요구 협상·합의, 추적성 유지. [K]
- Wieringa [V]
  - Engineering cycle 5단계: Problem investigation → Treatment design → Treatment validation → Treatment implementation → Implementation evaluation. Design cycle은 앞 3단계. 순서가 엄격하지 않고 재귀적으로 적용됩니다.
  - **Validation(구현 전, 설계가 가정을 만족하는지) vs Evaluation(구현 후)**을 구분합니다. 반복 시 evaluation이 다음 cycle의 investigation이 됩니다.
  - Problem investigation의 상세(이해관계자, 목표, 현상 설명, 원인·효과 평가)와 체크리스트 문구는 이번에 확인하지 못했습니다. [K]
- 시사점: "문제 조사(As-Is 이해) → 처방 설계 → **구현 전 검증** → 구현 → 구현 후 평가"는 jidoka의 `ie-audit`(조사) → `ie-design`(설계) → `ie-experiment`(사전 검증) → `ie-watch`(구현 후 평가) 순서와 거의 1:1로 대응합니다.

### 1.7 의사결정분석 — Clemen & Reilly (교재 원문 [V])

- 출처: **[CR3]** Clemen, R. T. & Reilly, T., *Making Hard Decisions with DecisionTools*, 3rd ed., Cengage, 2014 (©2013). **Ch. 2 "Elements of Decision Problems"** (pp.21–), **Ch. 3 "Structuring Decisions"**, 절 "Structuring Values", "Fundamental and Means Objectives" (pp.47–51). 이 교재의 절은 번호 없이 제목으로 구분됩니다.
- **의사결정 문제의 4요소** [V: CR3 Section 1 서문, Ch. 2]: values and objectives, decisions to make, uncertain events, consequences.
  - **Values vs Objectives** [V: Ch. 2 "Values and Objectives"]: values는 "the things that matter to us", objective는 "something specific we want to achieve and further defines our values".
  - **Decision context** [V: Ch. 2 "Values and the Current Decision Context"]: "the setting in which the decision occurs". "Every decision situation involves a specific context, and that context determines which objectives need to be considered." **Requisite decision model**: "includes all of the objectives that matter, and only those that matter, to the decision context at hand." 누락되면 "something is missing"라는 불안이 남고, 불필요한 목적은 주의를 흐립니다. 연습문제 2.3은 **맥락을 넓히면 계획 문제가 달라지는** 예를 다룹니다.
  - **Decisions to make** [V: Ch. 2 "Decisions to Make"]: 대안은 **최소 2개**("if there were no alternatives, then it would not be a matter of making a decision"), **결정 시점**(정보를 기다릴 수 있는가와 기다리는 비용), 순차 결정(dynamic decision situation)도 식별 대상. 보험·헤지도 대안.
  - **Uncertain events** [V: Ch. 2 "Uncertain Events"]: 불확실 사건의 가능한 결과를 outcomes라 하고, 결정 맥락에서 핵심 불확실 사건을 식별.
  - **Consequences** [V: Ch. 2 "Consequences"]; 선택된 대안과 불확실성 해소의 결합 결과. Ch. 2 말미의 **trade-off**(예: 현재와 미래 현금 사이, 시간 가치)가 모델링 대상임을 서술.
- **Ch. 3의 모델 구축 3단계** [V: CR3 Ch. 3 도입부]: (1) 값(values)·목적을 식별·구조화 — 단순 나열이 아니라 **fundamental objectives와 means objectives를 분리**하고 달성도 측정 방법을 지정, (2) 결정 요소를 논리 구조(influence diagram, decision tree)로 구조화, (3) 모든 요소의 정련·정밀 정의(결정할 사항과 대안이 정확히 무엇인지, 불확실 사건이 정확히 무엇인지, 결과를 목적별로 어떻게 측정할지).
- **Fundamental vs Means Objectives** [V: CR3 Ch. 3 "Fundamental and Means Objectives", pp.49–51]
  - "this is a critical step, because here we indicate those objectives that are important because they help achieve other objectives and those that are important simply because they reflect what we really want to accomplish."
  - 예: "minimize hours worked"는 means, "maximize time with family"는 fundamental.
  - 구조: **fundamental objectives는 위계(hierarchy)**, **means objectives는 네트워크**(하나의 수단이 여러 목적에 연결). 하위 fundamental objectives가 결과 측정의 기준이 됩니다. 분리의 목적은 "the appropriate objectives—fundamental, not means—are specified in the decision model"입니다. 수단 네트워크는 대안 생성에도 쓰입니다.
  - 이동 질문(원문 표, p.52): 위계에서 **위로** 올라가려면 "Of what more general objective is this an aspect?", **수단에서 근본 목적으로** 가려면 "**Why is that important?** (WITI)".
  - **"Getting the Decision Context Right"**(Ch. 3, pp.53–55): 맥락을 넓히면 고려할 대안이 크게 늘어납니다(예: 인턴 채용 → 마케팅 활동 강화 전반이면 정규직 채용·교육 등도 대안). 즉 **맥락(문제의 경계)을 어떻게 잡느냐가 대안 집합을 결정**합니다.
  - **목적 도출 질문 목록**(Keeney 1994, MIT Sloan Management Review 인용, 8개): wish list; 대안 식별; 문제·결함; 결과 예측; **goals, constraints, guidelines**; 다른 관점; strategic objectives; generic objectives. [V: CR3 Ch. 3 "Structuring Values" 표]
  - 맥락 적합성 점검: 목적 후보가 "decision context에 맞는가"를 확인(예: 인턴 채용에서는 '이익 극대화'가 너무 광범위해 제외). [V]
- 시사점: 의뢰인이 말하는 지표(means: 예 "리뷰 지연 줄이기")와 의뢰인이 정말 원하는 것(fundamental: 예 "결함 없이 빠르게 병합")을 **구분하는 단계가 접수 단계에 필요**하다는 근거입니다. 또한 대안 최소 2개, 결정 시점, 핵심 불확실성을 **의뢰 단계에서** 확정시키는 체크리스트로 직접 사용할 수 있습니다.

### 1.8 시스템 다이내믹스 — Sterman (교재 원문 [V])

- 출처: **[Ster]** Sterman, J. D., *Business Dynamics: Systems Thinking and Modeling for a Complex World*, Irwin/McGraw-Hill, 2000. **Ch. 3 "The Modeling Process"**, §3.2 The Client and the Modeler, §3.3 Steps of the Modeling Process (Table 3-1, p.86), §3.5.1 Problem Articulation: The Importance of Purpose (pp.89–90).
- **§3.2 Client** [V: Ster §3.2, pp.84–85]: client는 "the person who brings you in … champions your work, nor even the person who pays". 클라이언트는 "**the people you must influence for your work to have impact. … whose behavior must change to solve the problem**". 모델링은 "to help the client, not for the benefit of the modeler". 첫 단계는 "find out what the real problem is and who the real client is"이며 초기 접촉자는 gatekeeper일 수 있고 클라이언트 집단은 프로젝트 중 변할 수 있습니다. [V: §3.3]
- **§3.3 5단계** [V: Ster Table 3-1, p.86]: (1) Problem Articulation (Boundary Selection), (2) Formulation of Dynamic Hypothesis, (3) Formulation of a Simulation Model, (4) Testing, (5) Policy Design and Evaluation. §3.4 "Modeling Is Iterative".
- **Step 1 Problem Articulation의 4항목** [V: Table 3-1]
  - **Theme selection**: What is the problem? Why is it a problem?
  - **Key variables**: What are the key variables and concepts we must consider?
  - **Time horizon**: How far in the future should we consider? How far back in the past lie the roots of the problem?
  - **Dynamic problem definition (reference modes)**: What is the historical behavior of the key concepts and variables? What might their behavior be in the future?
- **"Always model a problem. Never model a system."** [V: Ster §3.5.1, p.89–90] 원문 근거: 문제가 아닌 전체 시스템을 모델링하면 "nothing could be excluded", 모델이 완성될 수 없고, 데이터를 모을 수 없으며, 가정을 검증할 수 없고, 클라이언트의 신뢰가 "authority of the modeler"에 의존하게 됩니다. "The art of model building is knowing what to cut out, and **the purpose of the model acts as the logical knife**." "A clear purpose is the single most important ingredient for a successful modeling study" — 명확한 목적은 클라이언트가 모델의 유용성을 따져 묻게 해줍니다. "What is the real problem, not just the symptom of difficulty?"
- **Reference mode** [V: Ster §3.5.1]: 문제를 "a pattern of behavior, unfolding over time"으로 서술한 "a set of graphs and other descriptive data showing the development of the problem over time". 프로젝트 내내 되돌아와 참조(refer back)하며, 클라이언트가 "short-term event-oriented worldview"에서 벗어나게 합니다. 문제 초기 특성화는 클라이언트 팀과의 논의, 문헌 조사, 데이터 수집, 인터뷰, 직접 관찰·참여로 얻습니다. 테스트 단계(Step 4)의 첫 항목이 **"Comparison to reference modes: Does the model reproduce the problem behavior adequately for your purpose?"**이므로 reference mode는 접수 산출물이자 검증 기준선입니다. [V: Table 3-1]
- **Time horizon** [V: Ster §3.5.1]: 시간 지평은 문제의 뿌리를 보여줄 만큼 과거로, 그리고 지연의 길이를 보여줄 만큼 미래로 멀어야 합니다. **클라이언트가 제시한 시간 범위는 회계연도 말·5개년 계획 같은 "milestones and round numbers"에 기반하는 경우가 많아 문제 동역학과 무관하므로 그대로 수용하지 말 것**. 경험칙: "several times as long as the longest time delays in the system, and then some". 시간 지평 선택이 문제 평가를 완전히 바꾼 사례(석유 산업 등)를 서술합니다.
- **Model boundary chart** [V: Ster §3.5.2, Table 3-2]: endogenous / exogenous / excluded 변수를 요약. "Model boundary diagrams are surprisingly useful and shockingly rare." 경계 차트가 클라이언트의 의심스러운 가정을 드러낸 사례가 있습니다.
- 시사점: **접수 단계의 핵심 산출물을 "문제 한 문장 + 핵심 변수 + 시간 지평 + reference mode(시간에 따른 현상 그래프)"로 확정**하라는 근거. reference mode는 `ie-watch`/`ie-audit`의 시계열 증거로 채울 수 있고, 이후 실험·시뮬레이션의 타당성 기준(재현 대상)이 됩니다.

### 1.9 시스템공학 개념 설계 — Blanchard & Fabrycky (교재 원문 [V])

- 출처: **[BF5]** Blanchard, B. S. & Fabrycky, W. J., *Systems Engineering and Analysis*, 5th ed., Pearson, 2011. **Ch. 3 "Conceptual System Design"**, §1 Problem Definition and Need Identification, §2 Advanced System Planning and Architecting, §3 System Design and Feasibility Analysis, §4 System Operational Requirements (§4.1–4.2), §5 System Maintenance and Support, §6 Technical Performance Measures (§6.1), §7 Functional Analysis and Allocation, §8 System Trade-Off Analyses, §9 System Specification.
- **§1 Problem Definition and Need Identification** [V: BF5 Ch.3 §1, pp.57–58]
  - 시작점은 "a 'want' or 'desire' … based on some 'real' deficiency". "It is important to commence by first defining the 'problem' and then defining the need". **"why is this particular system capability needed?"** 처음 인식한 필요(perceived need)가 문제를 풀지 못하는 경우가 흔합니다.
  - 문제 진술은 "specific qualitative and quantitative terms"로, "enough detail to justify progressing to the next step"이어야 합니다. 요구는 우선순위, 필요 일자, 소요 자원 추정과 함께 정의합니다.
  - 실패 패턴: 요구가 정의되기 전에 "personal interest or a political whim"으로 설계가 시작됨. 소프트웨어·IT에서는 "considerable coding and software development at the detailed level before adequately identifying the real need". 엔지니어가 고객을 참여시키지 않고 고객 필요를 안다고 믿는 경우. "design-it-now-fix-it-later".
  - **Needs analysis**: 막연한 want를 system-level requirement로 번역. 질문: 기능적으로 무엇이 필요한가, primary·secondary 기능은, 무엇을 언제·어디서·얼마나 자주 달성해야 하는가. "**The ultimate objective is to define the WHATs first, deferring the HOWs until later.**" 고객, 최종 사용자, 생산자, 주요 공급자가 참여하는 팀 접근과 "voice of the customer".
- **§3 Feasibility Analysis** [V: BF5 §3]: 필요가 정당화된 뒤 (1) 시스템 수준 설계 대안을 식별, (2) 성능·효과성·유지보수·수명주기 경제성 기준으로 실현 가능한 대안을 평가, (3) 선호 안을 권고. 물리적으로 실현 가능하고 일정·가용 자원 내에서 구현 가능한 대안으로 좁힘. 예: 강 횡단(터널·교량·공수·바지선·강 우회) 중 제한 요인(지질, 기상, 수문, 수명주기 비용)을 따져 교량으로 수렴.
- **§4 System Operational Requirements** [V: BF5 §4.1, 7개 요소]: (1) **Mission definition**(주·부 임무), (2) **Performance and physical parameters**, (3) **Operational deployment/distribution**, (4) **Operational life cycle (horizon)**, (5) **Utilization requirements**, (6) **Effectiveness factors**(figures-of-merit, 예: 가용도 Ao), (7) **Environmental factors**. §4.2는 교량·항공·의료 등 예시를 제시하며 "Ao 95%" 같은 정량 요구가 포함됩니다. (Ch. 3 말미 §9 System Specification 목차에도 "Operational Requirements (Need, Mission, Use Profile, Distribution, Life Cycle)"가 §3.1.2로 등장.)
- **§5 Maintenance and Support Concept** [V: BF5 §5]: 유지보수 수준, 수리 정책, 조직 책임, 유지보수 지원 요소 등을 정의하며 "provides the foundation that leads to the design and …"(설계와 지원 요구의 토대).
- **§6 TPM** [V: BF5 §6, §6.1]: "quantitative values (estimated, predicted, and/or measured) that describe system performance." TPM은 설계에 내재한 속성의 측정치이고 **design-dependent parameters(DDP)**가 그 기초. 예: MTBF, MTBM, MDT, Ao, 정보 처리 시간, 시설 이용률, LCC. 목적: "to influence the system design process to incorporate the right attributes". **"TPMs evolve primarily from the development of system operational requirements and the maintenance and support concept."** 일부 TPM은 서로 상충할 수 있으며 우선순위화가 필요(Fig. 17, QFD §6.2 활용).
- 개념 설계 흐름 [V: Fig. 요약]: Problem Definition and Identification of Need → System Design and Feasibility Analysis → System Requirements Analysis(Operational requirements, Maintenance and support concepts, TPMs, Functional analysis and allocation, System trade-off analyses) → System Architecture(System specification, SEMP, Conceptual design review).
- 시사점: **Need → Operational Requirements → TPM**의 파생 순서는 의뢰의 "모호한 필요(want)"를 측정 가능한 목표(TPM)로 내려오는 사다리이며, `ie-design`의 Need/Requirement/TPM 매핑과 KPI(K1–K5) 정의의 근거가 됩니다.
- ISO/IEC/IEEE 15288, INCOSE 판본 정보는 아래 §1.6 [V: 판본, K: 내용] 그대로이며 위 교재 내용으로 보완합니다.

### 1.10 방법론 엔지니어링 — Niebel & Freivalds (교재 원문 [V])

- 출처: **[NF13]** Freivalds, A., *Niebel's Methods, Standards, and Work Design*, 13th ed., McGraw-Hill. **Ch. 1 §1.2 "Methods and Standards Scope"**, Fig. 1.3 "The principal steps in a methods engineering program".
- **8단계** [V: NF13 §1.2]: (1) **Select the project**, (2) **Get and present the data**(도면·사양·수량·납기·수명 예측을 모아 질서 있는 형태로 기록, 공정도 작성이 도움), (3) **Analyze the data**(operation analysis의 접근: 작업 목적, 부품 설계, 공차·사양, 재료, 제조 공정, 셋업·공구, 작업 조건, 자재 운반, 레이아웃, 작업 설계), (4) **Develop the ideal method**(생산성·인간공학·안전보건 등 제약을 고려한 최선의 절차), (5) **Present and install the method**, (6) **Develop a job evaluation**(설치된 방법의 job analysis), (7) **Establish time standards**, (8) **Follow up the method**(정기적 감사: 기대 생산성·품질 달성 여부, 비용 추정 정확성, 추가 개선 가능성).
- 시사점: **프로젝트 선택과 데이터 수집이 분석에 앞서고, 마지막 단계가 정기 follow-up 감사**라는 점에서 `ie-audit`(분석)과 `ie-watch`(follow-up)의 분리를 지지합니다. 단 Step 1 프로젝트 선택의 기준은 이 장에서 Ch. 2로 위임되며 본 조사에서는 열람하지 않았습니다 [K].

### 1.11 BPM — Dumas et al. (교재 원문 [V])

- 출처: **[Dumas2]** Dumas, M., La Rosa, M., Mendling, J., Reijers, H. A., *Fundamentals of Business Process Management*, 2nd ed., Springer, 2018. **Ch. 1 §1.4 "The BPM Lifecycle"**, Fig. 1.7.
- **6단계 순환 수명주기** [V: Dumas2 §1.4, p.22–24]
  1. **Process identification**: "a business problem is posed. Processes relevant to the problem being addressed are identified, delimited, and interrelated." 산출물은 **process architecture**이며 보통 **performance measure 식별과 병행**.
  2. **Process discovery (as-is process modeling)**: 현재 상태를 as-is 모델로 문서화.
  3. **Process analysis**: as-is의 문제를 식별·문서화하고 가능하면 성과지표로 **정량화**. 산출물은 **우선순위가 매겨진 이슈 모음**(잠재 영향과 해결 노력 기준).
  4. **Process redesign (process improvement)**: 변경 옵션을 선택된 성과지표로 비교·분석. "process redesign and process analysis go hand-in-hand". 산출물은 to-be 모델.
  5. **Process implementation**: 조직 변경 관리 + 자동화.
  6. **Process monitoring**: 실행 데이터를 수집해 성과지표·성과 목표 대비 평가, 병목·반복 오류·이탈 식별. "the BPM lifecycle should be seen as circular": 모니터링 결과가 discovery/analysis/redesign으로 되돌아옴. Hammer 인용: "every good process eventually becomes a bad process".
- 시사점: **identification(문제 제기와 대상 프로세스 한정) → discovery(as-is) → analysis(정량 이슈 목록)**가 설계 이전의 3단계 접수/진단이라는 구조와 **monitoring → 재식별의 폐루프**의 근거. 이슈를 "영향×노력"으로 우선순위화하는 산출물은 `ie-audit`의 Pareto·L1–L4 로드맵과 직접 대응합니다.

---

## 2. 교차 비교

| 프레임워크 | 목표·의사결정 포착 | 제약 | As-Is | 라우팅 시점 |
|---|---|---|---|---|
| INFORMS | Business Problem Framing + 문제 진술 검증 [V] | 도메인 1–2 과업 [K] | Data 도메인 [V] | **Data 이후** Methodology Selection [V] |
| IISE | 정의상 "design/improve" [V] | BoK에 intake 규정 없음 [K] | 하위 방법론 위임 | 신규 설계 vs 개선 |
| Hillier & Lieberman | objectives·alternatives·의사결정 마감 [V: §2.1] | constraints, 타 부서와의 interrelationship [V: §2.1] | 데이터 수집·정제 [V: §2.2] | 정의·데이터 **이후** 모델 정식화 [V: 단계 순서] |
| Law | 목적·구체 질문·성과지표 [V: Step 1] | scope, 시간·자원 [V: Step 1] | 구조·절차 수집 → assumptions document [V: Step 2] | walk-through(Step 3) **후** 코딩(Step 4) [V] |
| Montgomery DMAIC | 헌장, 주/부 지표, CTQ [V: §2.2] | 범위(2–4일 헌장 규칙) [V] | SIPOC·VSM, 관찰 연구, 측정 시스템 평가 [V: §2.2–2.3] | 기존 개선=DMAIC, 신규=DFSS [V: §2.1] |
| Clemen & Reilly | fundamental vs means objectives, decision context [V] | 목적 도출의 goals·constraints 질문 [V] | (결정 모델 범위 밖) | 맥락 결정 → 대안·불확실성 구조화 [V] |
| Sterman | purpose, 문제 한 문장, reference mode [V] | 시간 지평·모델 경계(boundary chart) [V] | reference mode(과거 거동) [V] | 문제 정의가 **경계를 결정** [V] |
| Blanchard & Fabrycky | Need → Operational Requirements → TPM [V] | 환경·수명주기·경제 요소 [V: §4.1] | Needs analysis, feasibility [V] | WHAT 먼저, HOW 나중 [V] |
| Niebel | Select project [V] | 인간공학·안전·생산성 제약 [V: Step 4] | Get/present data, 공정도 [V] | 분석 후 ideal method [V] |
| Dumas BPM | Process identification + 성과지표 병행 [V] | process architecture 경계 [V] | Process discovery(as-is) [V] | analysis → redesign [V] |
| SE / Wieringa | 이해관계자 요구 / 문제 조사 | ConOps·제약 [K] | Problem investigation [V] | 문제 조사 후 처방 설계 [V] |

### 수렴하는 패턴

1. **문제 정의 → 방법론 선택의 순서는 모든 프레임워크에서 고정**이고 역전되지 않습니다. HL11 단계 1–2가 모델 정식화(5)보다 앞, Law Step 1–3이 코딩(Step 4)보다 앞, BF5 §1 Need가 §3 대안·§4 요구보다 앞, Sterman Step 1이 모델 정식화(Step 3)보다 앞. [V]
2. **문제 진술은 반복 정련되고 초기 진술은 부정확합니다.** HL11 "vague, imprecise", Law Step 1 "may not be stated correctly or in quantitative terms", BF5 "perceived need … doesn't really solve the problem", Mont8 Define tollgate "증상에 초점". 즉 intake는 1회 폼이 아니라 **합의될 때까지 도는 루프**입니다. [V]
3. **의뢰인이 말한 해결책/수단과 진짜 목적을 분리**합니다: Clemen means vs fundamental, BF5 "WHATs first, HOWs later", Mont8 "증상, 원인·해결책이 아님", Sterman "real problem, not just the symptom". [V]
4. **합의된 서면 산출물이 게이트**입니다: Mont8 프로젝트 헌장 + 단계별 tollgate, Law assumptions document + structured walk-through, BF5 system specification + conceptual design review, Dumas process architecture/as-is model. (Banks의 정량 문제 진술 공동 서명은 [S].) [V]
5. **데이터 가용성과 측정 신뢰성이 방법론 선택의 입력**입니다: INFORMS Data 도메인 순서 [V], HL11 §2.2 "key prerequisite", Mont8 Measure tollgate "측정 시스템 능력 문서화", Law Step 2 "No single person or document is sufficient". [V]
6. **신규 설계 vs 기존 개선 분기**: IISE 정의, Mont8 DMAIC/DFSS, Wieringa, BF5(신규 시스템의 Need), Niebel/Dumas(기존 방법·프로세스 개선). [V/S]
7. **구현 전 검증(validation)과 구현 후 평가(evaluation)는 별개**: Wieringa, Law "validation은 목적 종속적", HL11 §2.7 Test the model vs §2.9 Implementation, Dumas analysis·redesign vs monitoring. [V]
8. **문제의 범위·경계를 명시적으로 자르는 것이 방법론의 일부**입니다: Sterman "purpose acts as the logical knife"와 boundary chart, Clemen requisite model/decision context, Mont8 SIPOC과 "범위가 너무 크다" 규칙, Law "simple model로 시작", Dumas process identification의 delimit. [V]
9. **프로세스는 폐루프**입니다: Dumas "circular", Niebel Step 8 follow-up, Mont8 Control, HL11 §2.8 유지 프로세스. [V]

---

## 3. 공통 모델: IE Lab Research Intake & Routing Model

위 수렴 패턴을 합성한 **제안 모델**입니다 [합성]. 출처가 규정한 단일 표준이 아니라 저자의 합성이므로 설계 가설로 취급합니다. 각 요소 옆에 근거 교재의 절을 붙였습니다.

### 3.0 원칙 6개 (교재에서 가져온 가장 날카로운 개념)

| # | 원칙 | 출처 |
|---|---|---|
| P1 | **시스템이 아니라 문제를 접수한다.** 목적이 "what to cut out"을 결정하는 논리적 칼이며, 목적이 없으면 아무것도 제외할 수 없다. | Sterman §3.5.1 [V] |
| P2 | **근본 목적(fundamental)과 수단 목적(means)을 분리**한다. 의뢰인이 말한 지표나 해결책은 먼저 수단으로 간주하고 "Why is that important?"로 근본 목적까지 올라간다. | Clemen & Reilly Ch.3 [V], BF5 §1 "WHATs first, HOWs later" [V] |
| P3 | **문제는 현상의 시간 거동(reference mode)으로 고정**한다. 의뢰인이 준 시간 범위는 회계 주기 같은 round number일 수 있으므로 문제 내 가장 긴 지연의 수 배로 재설정한다. | Sterman §3.5.1 [V] |
| P4 | **결정 맥락(decision context)과 대안 집합을 의뢰 시점에 고정**한다. 대안 최소 2개, 결정 시점, 핵심 불확실성, 다른 부서와의 interrelationship, 마감. | Clemen Ch.2 [V], HL11 §2.1 [V] |
| P5 | **서면 가정 문서 + 이해관계자 walk-through가 분석 착수 게이트**다. 사전 배포는 walk-through를 대체하지 못한다. | Law5 §5.4.3, Step 3 [V] |
| P6 | **Need → Operational Requirements → TPM의 파생 사슬로 측정 가능한 성공 기준을 만든다.** TPM은 운영 요구와 유지·지원 개념에서 파생된다. | BF5 §4, §6.1 [V] |

### 3.1 방법론 선택 이전에 반드시 도출할 Intake Packet (확장판 9항목)

1차본의 5항목을 교재 대조 후 아래 9항목으로 정련했습니다. ★는 1차본에 없었거나 내용이 바뀐 항목.

| # | 항목 | 질문 / 산출물 | 근거 |
|---|---|---|---|
| 1 | ★**Client & Decision Maker** | 결정을 실제로 내리는 사람은 누구이고, 행동이 바뀌어야 하는 사람(client)은 누구인가? 연락 창구(gatekeeper)·후원자·비용 지불자와 다른가? | Sterman §3.2–3.3 [V], HL11 §2.1 [V] |
| 2 | ★**Problem Statement (증상 기준 한 문장)** | 문제 한 문장. **원인이나 해결책이 아니라 증상**을 서술하는가? 정량적으로 서술되었는가? 왜 문제인가? | Mont8 §2.2 tollgate (1) [V], Sterman Theme selection [V], BF5 §1 [V], Law Step 1 [V] |
| 3 | ★**Objectives: Fundamental vs Means** | 의뢰인이 요구한 것 중 수단은 무엇이고 근본 목적은 무엇인가? 근본 목적 위계와 수단 네트워크. 결정 맥락에 맞는 목적만 포함했는가(requisite)? | Clemen Ch.2–3 [V] |
| 4 | **Decision Context & Alternatives** | 이 결과로 누가 어떤 결정을 언제까지 내리는가? 대안은 최소 2개인가? 결정을 미룰 때의 비용은? 핵심 불확실성은? 의사결정 맥락을 넓히면 대안이 늘어나는가? | Clemen Ch.2–3 [V], HL11 §2.1 [V] |
| 5 | **Constraints / Boundaries** | 범위 안/밖(SIPOC 또는 boundary chart: endogenous/exogenous/excluded), 변경 불가 사항, 예산·시간·권한, 타 부서와의 interrelationship. 헌장을 2–4일 안에 쓸 수 있을 만큼 범위가 좁은가? | Mont8 §2.2 [V], Sterman Table 3-2 [V], HL11 §2.1 [V] |
| 6 | ★**Reference Mode & Time Horizon** | 문제 변수들의 과거 거동 그래프(필요 시 예상 미래 거동), 시간 지평(가장 긴 지연의 수 배), 핵심 변수. | Sterman Table 3-1 [V] |
| 7 | **Current System (As-Is)** | 현재 프로세스는 실제로 어떻게 돌아가는가? 단일 사람/문서에 의존하지 않고 SME를 식별했는가? 프로세스 맵(SIPOC/VSM)과 관측 근거. | Mont8 §2.2–2.3 [V], Law Step 2 [V], Dumas §1.4 discovery [V] |
| 8 | **Data / Observability & Measurement Validity** | 어떤 데이터가 있고 완전·정확한가? 과거 기록이 불완전하면 새로 관찰할 수 있는가? 측정 시스템 능력은 문서화되었는가? 데이터 수집 가정 기록. | HL11 §2.2 [V], Mont8 §2.3 [V], INFORMS Data [V] |
| 9 | ★**Success Chain: Need → Operational Requirement → TPM (+ Stopping)** | 필요(Need)를 기능적 WHAT으로 서술하고, 운영 요구(임무·성능·배치·수명주기·가동률 등)로 내리고, 정량 지표(TPM)와 목표값, 상충하는 TPM의 우선순위, 성공 판정과 중단 기준, 인도물 형태. | BF5 §1·§4·§6 [V], Mont8 헌장 주/부 지표 [V], Law Step 1 performance measures [V] |

### 3.2 접수 게이트 (3단 tollgate) [합성]

| 게이트 | 통과 조건 | 근거 |
|---|---|---|
| **G1 Define 게이트** | Intake #1–6이 채워지고 의뢰인이 확인. 문제 진술이 증상 기준이며, 이해관계자가 모두 식별되고, 범위가 너무 작거나 크지 않다. | Mont8 Define tollgate 7문항 [V] |
| **G2 Measure/As-Is 게이트** | #7–8이 채워지고 측정 신뢰성이 문서화됨. 데이터 출처·수집 결정·충분성 질문에 답할 수 있음. 가정 기록. 이 시점에 헌장·목표·범위를 재검토. | Mont8 Measure tollgate [V] |
| **G3 Assumptions 게이트** | 분석 설계가 서면 assumptions document(개요·프로세스 흐름·서브시스템·단순화 가정과 이유·한계·데이터 요약·출처)로 정리되고, SME·관리자와 항목별 walk-through를 마쳐 오류가 수정됨. | Law5 §5.4.3 [V] |

게이트 통과 전에는 어떤 분석 도구도 실행하지 않습니다. 단 각 게이트는 비엄격 순서입니다(Law "go back to a previous step", HL11 "overlapping phases").

### 3.3 라우팅 결정표

질문 순서가 곧 라우팅 순서입니다. 라우팅은 G1을 통과한 뒤에만 수행합니다.

| 질문 | 예 → | 아니오 → |
|---|---|---|
| Q1. 시스템/워크플로가 **아직 실행되지 않았는가** (계획 단계)? | **Pre-execution Design** (`ie-design`) | Q2 |
| Q2. 결정이 **과거 실행 결과의 원인 진단**인가 (이미 일어난 일)? | **Diagnostic / Audit** (`ie-audit`) | Q3 |
| Q3. 결정이 **시간에 따른 안정성·드리프트 감시**인가? | **Longitudinal Monitoring** (`ie-watch`) | Q4 |
| Q4. 결정이 **"A를 B로 바꾸면 나아지는가"** 비교인가? | **Controlled Experiment / Simulation** (`ie-experiment`) | 의뢰 재정의(문제 진술 루프로 복귀) |

교재 기반 보조 규칙
- **Q1 분기 근거**: 신규 필요면 Need→Requirement→TPM(BF5), 기존 프로세스 개선이면 as-is 중심(Mont8 DMAIC, Dumas, Niebel). 개선 중 신규 설계가 필요해지면 DFSS로 전환(Mont8 §2.1 [V]).
- **데이터 게이트**: Q2·Q3는 관측 가능한 데이터가 전제입니다. #8에서 측정 신뢰도가 확인되지 않으면 진단 결과를 내지 말고 먼저 측정 체계(`ie-setup`)로 라우팅(Mont8 Measure tollgate, HL11 §2.2).
- **선행 의존**: Q4(실험)는 As-Is(진단/감시 결과)로 기준선과 **reference mode**를 확보해야 합니다. reference mode가 없으면 모델이 문제 거동을 재현하는지 검증할 수 없습니다(Sterman Step 4 "Comparison to reference modes").
- **한 의뢰, 여러 단계**: Wieringa investigation → design → validation → evaluation, Dumas의 identification → discovery → analysis → redesign → implementation → monitoring처럼 **연쇄**가 정상이며 라우팅 결과는 순서 있는 계획일 수 있습니다.
- **"실행하지 않기로 한 방법" 기록**: 선택하지 않은 방법과 사유를 남깁니다(헌장의 out-of-scope, Sterman "what to cut out").

### 3.4 전달(Delivery) 단계

| 단계 | 내용 | 근거 |
|---|---|---|
| 중간 검토 | assumptions document walk-through, 단계별 tollgate | Law5 §5.4.3 [V], Mont8 §2.1 [V] |
| 결과 | 질문 → 결정 → 근거 → 한계의 역추적 가능한 보고. OR 팀은 자문 역할이므로 **대안을 가정·정책 파라미터 범위별로 제시**하고 결정은 의사결정자가 내림. | HL11 §2.1 [V] |
| 인도 형태 | 일회 보고 / 문서화된 모델 시스템 / 지속 모니터링. 반복 사용 모델은 유지 프로세스 포함. | HL11 §2.8 [V], INFORMS Deployment·Lifecycle [V] |
| 구현 참여 | 분석팀이 구현 개시에 참여해 결과가 운영 절차로 정확히 번역되는지 확인 | HL11 §2.9 [V] |
| 폐루프 | 모니터링·follow-up이 다음 문제 식별의 입력 | Dumas §1.4 [V], Niebel Step 8 [V], Wieringa [V] |

---

## 4. jidoka 재설계에 대한 시사점

아래는 조사 결과에서 도출한 **제안** [합성]이며 현재 스킬의 실제 구현(저장소 코드)은 열람하지 않았습니다. 기존 파일은 수정하지 않았습니다. 스킬 설명은 세션에 노출된 요약 기준입니다.

### 4.1 스킬별 구체 시사점

| 스킬 | 현재(설명 기준) | 교재 근거 | 제안 |
|---|---|---|---|
| `ie-setup` | DB 부트스트랩, 모델 관측, 과금/가격, 저장소 운영 컨텍스트 기록 | Mont8 Measure(측정 시스템 능력), HL11 §2.2(데이터 정제), Sterman Client 식별 | (a) "저장소 운영 컨텍스트"에 **Client & Decision Maker**, 의사결정 마감, **Fundamental vs Means 목적**, **시간 지평**을 기록하는 intake 항목 추가. (b) 텔레메트리의 **측정 타당성(데이터 완전성·중복·기록 방식 변경)** 점검을 setup 산출물에 포함해 G2를 setup에서 닫음. |
| `ie-design` | 사전 설계(DSM, STPA/Bowtie, 3-tier 위험 권한, 자원 벡터) | BF5 Need→Req→TPM, Clemen decision context·대안, Law walk-through | (a) 에픽 입력 서식을 **Need(WHAT) → Operational Requirements(임무·성능·수명주기·가동률) → TPM(목표값·우선순위)** 로 구조화. (b) **대안 최소 2개와 결정 시점**을 design-lint 필수 필드로. (c) 결과물에 단순화 가정·한계·출처를 담은 **assumptions 문서**와 walk-through 체크리스트(항목별 확인 로그) 포함. |
| `ie-audit` | 사후 진단: MSA 함정, K1–K5, MAST Pareto, 임계 경로, L1–L4 로드맵 | Mont8 Define·Measure tollgate, Dumas analysis(우선순위 이슈 목록), Sterman reference mode | (a) 진단 보고서 서두에 **reference mode**(핵심 KPI의 과거 시계열 그래프)와 **증상 기준 문제 한 문장**을 요구. (b) L1–L4 로드맵의 항목 우선순위를 Dumas식 **영향×노력**으로 표기. (c) MSA를 audit 내부 항목이 아니라 **공통 G2 게이트 결과 참조**로 승격(감사 전에 측정 시스템 능력 확인). |
| `ie-watch` | 주/구간 단위 벡터층 기술 통계, 모델 믹스 변화, 경계 위반 | Sterman reference mode·time horizon, Niebel Step 8 follow-up, Dumas monitoring | (a) 감시 주기·윈도우를 **가장 긴 지연의 수 배**로 근거 있게 설정(주 단위 고정 금지). (b) 감시 결과가 **재접수(G1)**를 촉발하는 규칙(reference mode와 괴리가 커지면 문제 재정의)을 명시. |
| `ie-experiment` | 시딩 결함 보정, 짝지은 재생, 검정력·베이지안 중단, SimPy | Law Step 1–3·6, Sterman Step 4, Mont8 Measure | (a) **입구 조건**: 합의된 목적·성과지표(Step 1), **assumptions document + walk-through 완료(Step 3)**, As-Is 기준선/reference mode가 없으면 실행 거부. (b) **validation은 목적 종속적**임을 반영해 모든 실험 보고서에 "어떤 결정을 위한 타당성인가"를 명시. (c) 시뮬레이션 재생 결과는 **reference mode 재현 여부**를 우선 보고. |

### 4.2 신규/공통 요소

1. **Intake 게이트(G1–G3) 신설.** 현재 `ie-setup`이 환경 설정 중심이므로 §3.1 Intake Packet을 받는 단계가 별도로 필요한지가 검토 대상입니다. 후보: `ie-setup` 확장 또는 단일 라우터 스킬. 기존 스킬 목록 점검 후 결정해야 합니다.
2. **라우팅을 명시적 결정표로.** §3.3의 Q1–Q4를 단일 진입점에서 분기시키고 각 스킬 설명의 "사용 시점"을 이 질문에 맞춥니다. 부족한 곳은 `ie-audit`/`ie-watch` 경계(진단 vs 감시)입니다.
3. **"실행하지 않은 방법" 기록.** 선택하지 않은 방법과 사유를 남기면 도구를 맹목적으로 전부 돌리는 것을 구조적으로 막습니다(Sterman, 헌장 out-of-scope).
4. **순서 대응**: audit(Dumas discovery·analysis / Wieringa investigation) → design(redesign / treatment design) → experiment(validation / Law Step 6–9) → watch(monitoring / evaluation / Niebel Step 8). 각 단계는 독립 진입이 가능해야 합니다(비엄격 순서 [V]).
5. **게이트는 문서가 아니라 실행 가능한 검사로.** Mont8 tollgate 7문항, Law walk-through 체크리스트는 design-lint류의 **검사 항목**으로 구현해야 오래된 규칙 문서로 남지 않습니다. 구현 시 위치는 해당 스킬의 CONTRACT/헤더에 기록.

---

## 5. 미확인 항목 (후속 확인 필요)

- INFORMS JTA 본문의 도메인별 세부 과업(특히 제약·가정 문서화, 성공 지표 과업 문구)
- Taha, Winston 본문의 문제 정의·데이터 수집 절
- Banks et al. 5판 12단계의 정확한 단계명과 쪽수, 정량적 문제 진술 공동 서명 문구 [S 유지]
- ASQ 원문 BoK의 Define 도구 목록, "operational definition"의 소속 단계 (Mont8 Ch.2에는 해당 용어가 없음)
- Shook의 A3 양식 전체 항목
- ISO/IEC/IEEE 15288:2023 §6.4.2 및 INCOSE Handbook 5th ed. 활동·산출물 원문
- IISE 원문 정의 문구
- Wieringa 책의 Problem investigation 체크리스트 원문
- Niebel Ch. 2의 프로젝트 선택 기준, Dumas Ch. 2(Process identification 상세), Clemen Ch. 3 "Measuring Achievement"(정성 목적의 구성 척도), Sterman Ch. 3 §3.5.2 이후 단계 — 이번에 읽지 않음
- 교재 쪽수는 PDF 본문에 찍힌 표기를 따랐으며 일부는 "부근"입니다. 정확한 쪽수가 필요하면 PDF 원본 확인.

## 6. 참고문헌

### 6.1 교재 (로컬 PDF 원문 확인 [V])

경로: `/home/shiro/Documents/Github/shiro-el/study-notes/books/` 하위 해당 장 PDF.

- **[HL11]** Hillier, F. S. & Lieberman, G. J. *Introduction to Operations Research*, 11th ed., McGraw-Hill, 2021. 폴더 `21 …`, Ch. 2.
- **[Mont8]** Montgomery, D. C. *Introduction to Statistical Quality Control*, 8th ed., Wiley. 폴더 `25 …`, Ch. 2 "The DMAIC Process".
- **[Law5]** Law, A. M. *Simulation Modeling and Analysis*, 5th ed., McGraw-Hill, 2015. 폴더 `28 …`, Ch. 1 (§1.7), Ch. 5 (§5.1, §5.4.3).
- **[CR3]** Clemen, R. T. & Reilly, T. *Making Hard Decisions with DecisionTools*, 3rd ed., Cengage, 2014. 폴더 `29 …`, Ch. 2, Ch. 3.
- **[Ster]** Sterman, J. D. *Business Dynamics*, Irwin/McGraw-Hill, 2000. 폴더 `38 …`, Ch. 3.
- **[BF5]** Blanchard, B. S. & Fabrycky, W. J. *Systems Engineering and Analysis*, 5th ed., Pearson, 2011. 폴더 `39 …`, Ch. 3.
- **[NF13]** Freivalds, A. *Niebel's Methods, Standards, and Work Design*, 13th ed., McGraw-Hill. 폴더 `27 …`, Ch. 1.
- **[Dumas2]** Dumas, M. 외 3인. *Fundamentals of Business Process Management*, 2nd ed., Springer, 2018. 폴더 `36 …`, Ch. 1.

### 6.2 기타

- INFORMS Certified Analytics Professional. *CAP Exam Blueprint 2024 Draft*. https://certifiedanalytics.org/storage/app/media/CAP_Exam_Blueprint_2024_Draft.pdf
- INFORMS. *INFORMS Analytics Framework / Job Task Analysis*. https://certifiedanalytics.org/informs-analytics-framework
- IISE. *Body of Knowledge (ISEBoK)*. https://iise.org/iebok
- Taha, H. A. *Operations Research: An Introduction*, Pearson.
- Winston, W. L. *Operations Research: Applications and Algorithms*, Cengage.
- Law, A. M. *Simulation Modeling and Analysis*, McGraw-Hill; WSC 2025 tutorial https://www.informs-sim.org/wsc25papers/inv124.pdf; WSC 2001 https://www.informs-sim.org/wsc01papers/004.PDF
- Banks, J., Carson, J. S., Nelson, B. L., Nicol, D. M. *Discrete-Event System Simulation*, 5th ed., Pearson, 2010.
- Shook, J. *Managing to Learn*, Lean Enterprise Institute, 2008. https://www.lean.org/wp-content/uploads/2021/01/managing-to-learn-foreward.pdf
- ASQ / Green Belt Define 교육 자료(2차). https://www.quantico.marines.mil/Portals/147/Offices_and_Staff/G7_Performance_ExternalAffiars/Guides/Student_Guides/Student Guides - Green Belt Part 2 - DEFINE 1-30-2024.pdf
- ISO/IEC/IEEE 15288:2023, *Systems and software engineering — System life cycle processes*, 2nd ed.
- INCOSE. *Systems Engineering Handbook*, 5th ed., Wiley, 2023.
- Wieringa, R. J. *Design Science Methodology for Information Systems and Software Engineering*, Springer, 2014. https://link.springer.com/10.1007/978-3-662-43839-8
