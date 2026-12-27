"""
화면 검수 목록 뽑기 (물리 과제만)
사용법: 2_판정결과 폴더에서  python pick_review_ids.py
출력:
  review_all4_wrong.txt    4개 모델 다수결이 모두 엔진과 다른 샘플 (1순위)
  review_strong3_wrong.txt 강한 3개 모델이 모두 엔진과 다르고 1순위가 아닌 샘플 (2순위)
  review_summary.csv       위 샘플의 모델별 정답 여부
txt 파일은 한 줄에 sample_id 하나라서 Unity의 Id List Path에 바로 넣으면 됨
"""
import pandas as pd

MODELS = ["claude-sonnet-5-5", "gpt-5.6-terra", "gemini-3.1-pro-preview", "gemini-3.1-flash-lite"]
STRONG = MODELS[:3]
PHYS = ["계산형", "충돌형"]

cols = {}
base = None
for m in MODELS:
    df = pd.read_csv(f"all_{m}_majority.csv", sep=None, engine="python", encoding="utf-8-sig")
    df = df[df["task_group"].isin(PHYS)]
    if base is None:
        base = df[["sample_id", "scene_id", "task_group", "engine_outcome_changed"]].set_index("sample_id")
    cols[m] = df.set_index("sample_id")["majority_accuracy"].astype(float)

t = base.join(pd.DataFrame(cols))
right = t[MODELS] >= 1  # 다수결이 엔진과 같으면 True

all4 = ~right[MODELS].any(axis=1)
strong3 = ~right[STRONG].any(axis=1) & ~all4

def save(mask, name):
    sub = t[mask].sort_values(["task_group", "sample_id"], ascending=[False, True])  # 충돌형 먼저
    with open(name, "w", encoding="utf-8") as f:
        f.write("\n".join(sub.index) + "\n")
    print(name, len(sub), sub["task_group"].value_counts().to_dict())

save(all4, "review_all4_wrong.txt")
save(strong3, "review_strong3_wrong.txt")

out = t[all4 | strong3].copy()
out["priority"] = all4[all4 | strong3].map({True: 1, False: 2})
out.sort_values(["priority", "task_group", "sample_id"], ascending=[True, False, True]).to_csv(
    "review_summary.csv", encoding="utf-8-sig")
print("모델 파일 행 수(물리):", {m: len(cols[m]) for m in MODELS})
