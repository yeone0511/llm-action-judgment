# DPO 매칭과 라벨 비교

Python 3.10 이상, 표준 라이브러리만 사용한다. 판정 모듈을 import하거나 LLM API·엔진을 실행하지 않는다. 입력 자료와 기존 코드·검수는 수정하지 않는다.

프로젝트 루트 `AI리빙랩`에서 실행한다.

```powershell
python -B -m unittest discover -s "공유_S3_본실험/5_DPO/code" -p "test_*.py" -v
python -B "공유_S3_본실험/5_DPO/code/dpo_matching.py"
```

기본 출력 파일이 이미 있으면 덮어쓰지 않고 중단한다. 재실행은 새 출력 폴더를 지정한다.

```powershell
python -B "공유_S3_본실험/5_DPO/code/dpo_matching.py" --output "공유_S3_본실험/5_DPO/reproduction"
```

`analysis/output_manifest.json`의 상대 경로별 SHA-256을 비교하면 출력 폴더가 달라도 동일한 결과인지 확인할 수 있다. 코드·설정·입력이 같으면 보고서와 CSV/JSONL도 동일하게 생성된다. 입력 해시는 `analysis/input_manifest.json`에 기록한다.

실행 순서는 물리 10개 사전 테스트 → 10월 규칙형 frozen validate 테스트 → 본수집 원본 연결 → 엔진 및 모델별 쌍 생성 → 오류 분석 → 두 번 생성한 결과 바이트 비교 → 입력 해시 재검사 → 신규 파일 저장이다. 사전 테스트 실패나 식별자·원본 불일치가 있으면 중단한다.

`config.json`에 입력 경로, 로그 탐색 루트, 모든 성공×실패 정책과 규칙형 실패 코드 정책을 명시했다. 물리 테스트 전용 10줄 파일이 없어 문서화된 12줄 샘플의 앞 10개를 사용한다. 규칙형 파일럿은 10월 22일 파일의 엔진 validate만 사용하고 같은 state의 반복 행은 한 번만 센다.

규칙형 `source_log`는 본수집 `rule_<model>.jsonl`에서 가져온다. 여기에서 LLM 개별 반복 판정을 읽거나 majority를 다시 계산하지 않는다. 원본 탐색 로그의 agent step, episode, 실행 전 observation 해시, validate 행동과 엔진 라벨·실패 코드가 모두 일치해야 연결한다. oracle step이나 행동 후 observation은 사용하지 않는다.

최종 기준은 물리형 동일 scene_id, 규칙형 동일 state_id 안의 모든 성공×실패 조합이다. 각 출처의 success=true를 chosen, success=false를 rejected로 사용한다. 실패 사유 필터는 없으며 goal_not_met, invalid_action, 기타 코드나 null도 실패이면 모두 포함한다. 엔진과 4개 모델의 기존 다수결 라벨에 같은 기준을 적용하고 오류 유형 3종은 유지한다. 물리형 filter_passed 유효성 기준은 그대로 유지한다.

수정 전 코드와 결과는 `../previous_documented_physical_errors.zip` 하나로 보존했다. 기본 `pairs/`, `analysis/`는 수정된 최종 결과이며, `analysis/policy_change_comparison.csv`와 보고서에서 출처·과제별 수정 전후 쌍 수와 오류율을 비교한다. 보존 ZIP은 재현 시 비교 기준 입력으로 읽기 때문에 함께 유지한다.

저장된 결과의 원본 대조와 별도 프로세스 재실행 검증:

```powershell
python -B "공유_S3_본실험/5_DPO/code/verify_outputs.py"
```

쌍 JSONL에는 원문 `chosen`, `rejected`, 각각의 원본 ID·엔진 증거·majority 라벨 행 출처·observation이 들어 있다. 규칙형 후보에 별도 원본 action_id가 없어 `state_id:SHA256(원문 행동의 JSON)`을 안정적인 파생 ID로 사용한다. 이는 새 행동 생성이 아니다. dict는 키 순서만 정규화하고 문자열은 그대로 쓴다.

원본 prompt는 `pairs/contexts.jsonl`에 장면/상태당 한 번 저장한다. 쌍의 `context_id`로 연결한다. 물리형 원본에는 prompt가 없어 scene만 보존한다. 검증용 엔진 라벨·출처는 학습 prompt 입력에서 분리해야 한다.

CSV는 Excel에서 한글을 읽을 수 있도록 UTF-8 BOM으로 저장한다. `wrong_pair_rate`는 0~1 비율이고 분모가 0이면 `N/A`다. `pair_error_summary.csv`는 모델×과제 및 모델 전체, `pairs_per_task.csv`는 엔진을 포함한 출처×과제, `pairs_per_scene.csv`는 쌍이 없는 장면도 포함한다. 실패 사유 제외 내역 CSV와 중복되는 적격 rejected 수 열은 최종 결과에서 제거했다.
