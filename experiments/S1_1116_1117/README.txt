11/16 공유 파일 (S1 작업용)

physics/
  pilot_physics.jsonl      파일럿용 180줄. filter_passed가 true인 줄만 사용
  physics_samples_12.jsonl 테스트용 샘플 12줄 (도미노 짝 포함)
13_llm_pipeline/
  llm_client.py            LLMEvaluator 판정 프롬프트, fail_reason 목록 (10/22 버전. 이후 수정본이 있으면 그걸 기준으로)
  rejudge.py               재판정 스크립트
  analyze_judge.py         기존 판정 분석 (참고용)
  llm_stack_check.py       쌓기 사전 점검 (프롬프트 참고용)
  llm_roll_check.py        굴리기 사전 점검 (프롬프트 참고용)
  reports/pilot_judge_report_2026-10-22.md  재판정 리포트 (애매했던 규칙 사례 포함)
  rejudge/2026-10-22/      규칙형 재판정 데이터, 4개 모델 x 240줄
검수표/                     검수 양식과 스크립트

용어는 Notion '연구 질문과 가설' 1절 기준.
