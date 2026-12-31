# 체화 에이전트의 선호 데이터 구축을 위한 과제 유형별 LLM 행동 성공 판정의 신뢰성 평가

Evaluating the Reliability of LLM Action Success Judgments by Task Type for Building Preference Data for Embodied Agents

논문에 사용한 판정 문항, 정답 라벨, LLM 판정 결과, 분석 코드를 모은 저장소입니다.
규칙(방 탐색), 쌓기, 충돌(굴리기, 도미노) 과제에서 LLM 네 종의 행동 성공 판정을 규칙 검사 코드(오라클)와 Unity 시뮬레이터의 정답과 비교합니다.

## 구성

| 폴더 | 내용 |
|---|---|
| `unity/` | Unity 6000.3.25f1 프로젝트. 장면 생성(`PhysicsSampleGenerator.cs`), 재생과 검사(`PhysicsSampleReplay.cs`) |
| `pipeline/11_mock_oracle` | 규칙 검사 코드(오라클) |
| `pipeline/10_templates`, `12_task_generator` | 방 탐색 과제 템플릿과 생성 코드 |
| `pipeline/13_llm_pipeline` | LLM 판정 코드. `rejudge.py`로 실행, 물리 과제 프롬프트는 `common/llm_client_common.py` |
| `pipeline/dpo`, `posthoc_reasons`, `review`, `physics` | 학습 쌍 구성, 사후 설명 수집, 검수표, 쌓기 공식 대조 |
| `experiments/S0`~`S2` | 파일럿 |
| `experiments/S3_본실험` | 본실험 |
| `experiments/S4_추가실험` | 심사 후 추가 판정과 시뮬레이터 설정 검사 |
| `docs/` | 방 탐색 과제의 규칙 문서, 검수 기준표 |

## 논문 내용과 파일

| 논문 | 파일 |
|---|---|
| 물리 과제 696개 문항과 정답 | `experiments/S3_본실험/1_장면/main_physics_1121_cut.jsonl` |
| 필터를 통과한 605개 문항 | 위 파일에서 `experiments/S3_본실험/1_장면/ids_all605.txt`의 문항 |
| 모델별 판정 결과(3회, 다수결) | `experiments/S3_본실험/2_판정결과/all_<모델>.jsonl`, `all_<모델>_majority.jsonl` |
| 물리 과제 화면 검수 | `experiments/S3_본실험/3_화면검수/` |
| 규칙 과제 검수 100건 | `experiments/S3_본실험/4_검수/규칙형_두번째검수/` |
| 규칙 과제 추가 검수 69건(68건 일치) | `experiments/S3_본실험/4_검수/규칙형_추가검수_69건/규칙형_69건_규칙검수.xlsx` |
| 규칙 과제 정답 1,022개 코드 대조 | `experiments/check_rule_labels.py` |
| 잘못된 학습 쌍 | `experiments/S3_본실험/5_DPO/` |
| 오류의 사후 설명 | `experiments/S3_본실험/7_오답이유/` |
| 후보 순서를 섞은 GPT 재판정 | `experiments/S4_추가실험/후보순서_섞기/` |
| 필터에서 제외한 91개 문항의 판정 | `experiments/S4_추가실험/필터제외_91문항/` |
| reasoning effort high 재판정 | `experiments/S4_추가실험/effort_high_62문항/` |
| 시간 간격, 반복 계산 횟수, 판정 시점 검사 | `experiments/S4_추가실험/시뮬레이터_설정/` |
| 장면 단위 부트스트랩(5.2절), 제외 문항을 포함한 학습 쌍 비율(표 A-8) | `experiments/S4_추가실험/재분석.py` |

파일 안의 `규칙형`, `계산형`, `충돌형`은 논문의 규칙, 쌓기, 충돌 과제입니다.

## 판정 코드 실행

```bash
cd pipeline/13_llm_pipeline
python -m pip install -r requirements.txt
cp .env.example .env   # API 키 입력
python rejudge.py --help
```

## 참고

- 공개하면서 노트북의 계정 정보와 파일 안의 개인 폴더 경로를 지웠습니다. 판정 값은 바꾸지 않았습니다.
- API 모델은 시간이 지나며 바뀔 수 있어 같은 결과가 나오지 않을 수 있습니다.
- `experiments/S3_본실험/6_전체분석_자동화/review/rule_69_ai_assisted_review.csv`는 예비 검수본이며, 논문의 69건 결과는 위 표의 xlsx 파일입니다.
