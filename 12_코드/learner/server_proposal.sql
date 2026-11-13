-- 학생 모델 저장 제안 (learner-v0.2, 11/12 · 승준 검토용, 미적용)
-- 1) 개념 기본값 (모든 계정 공통). 처음엔 05_피드백자료/learner_params_*_v0.json 값을 넣고, 사용자가 쌓이면 익명 집계로 다시 추정
CREATE TABLE public.learner_concept_params (
  concept_code varchar(64) PRIMARY KEY,            -- MATH-2022-... (120개)
  p_init numeric(4,3) NOT NULL, p_learn numeric(4,3) NOT NULL,
  p_slip numeric(4,3) NOT NULL, p_guess numeric(4,3) NOT NULL,
  difficulty_offset numeric(4,3),                  -- 등급으로 처음 값을 정할 때 정답률 보정 (null=없음)
  strategies varchar(16)[] NOT NULL,               -- 쓸 수 있는 설명 방식 순서
  params_version varchar(32) NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);
-- 2) 학생별 개념 숙달 (계정마다). 망각은 읽을 때 계산하므로 마지막 갱신 시각을 저장
CREATE TABLE public.learner_concept_state (
  owner_id uuid NOT NULL, concept_code varchar(64) NOT NULL,
  mastery numeric(5,4) NOT NULL, observations integer NOT NULL DEFAULT 0, slips integer NOT NULL DEFAULT 0,
  source varchar(16) NOT NULL DEFAULT 'DEFAULT' CHECK (source IN ('DEFAULT','SELF_REPORT','DIAGNOSTIC')),
  updated_at timestamptz NOT NULL,
  PRIMARY KEY (owner_id, concept_code)
);
-- 3) 오개념 사건과 설명 방식 결과
CREATE TABLE public.learner_misconception_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_id uuid NOT NULL, misconception_id varchar(16) NOT NULL, concept_code varchar(64),
  feedback_id uuid,                                 -- public.feedback_results(id)
  strategy varchar(16) NOT NULL CHECK (strategy IN ('REFUTATION','GRAPH','PREREQ','WORKED_STEPS')),
  visual_missing boolean NOT NULL DEFAULT false,    -- GRAPH 지시했지만 그림이 안 나옴 (다음에 다시 시도 가능)
  outcome varchar(8) CHECK (outcome IN ('IMPROVED','PARTIAL','NOT_YET')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON public.learner_misconception_events (owner_id, misconception_id, created_at DESC);
-- 4) 이미 반영한 평가 (워커 재시도 때 두 번 반영하지 않도록, 교사가 채점을 고치면 재생 순서로도 씀)
CREATE TABLE public.learner_evaluation_log (
  owner_id uuid NOT NULL, evaluation_id uuid NOT NULL, applied_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (owner_id, evaluation_id)
);
-- 5) 초기값 출처 (앱 등급 입력칸·초기 진단 시험: 구현 예정). 과정마다 마지막 값 하나
CREATE TABLE public.learner_priors (
  owner_id uuid NOT NULL, course_code varchar(32) NOT NULL,   -- MATH-2022-CAL1
  grade smallint NOT NULL, scale varchar(16) NOT NULL CHECK (scale IN ('MOCK_9','SCHOOL_5')),
  source varchar(16) NOT NULL CHECK (source IN ('SELF_REPORT','DIAGNOSTIC')),
  theta numeric(5,3), theta_se numeric(5,3),        -- 진단 시험일 때만
  learned_units varchar(64)[],                      -- 배운 단원 (null=모름)
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (owner_id, course_code)
);
-- 계정 삭제 시 2)~5) 삭제. 교사가 채점을 고치면 그 계정의 확정 평가를 시간순으로 다시 반영(재생)한다.
-- 성적(등급)은 민감 정보: 입력은 선택, 동의 문구에 포함.
