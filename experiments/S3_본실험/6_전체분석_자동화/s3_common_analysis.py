from pathlib import Path

import json
import numpy as np
import pandas as pd

def load_jsonl_files(file_paths):
    data = {}
    for name, path in file_paths.items():
        with open(path, "r", encoding="utf-8-sig") as f:
            data[name] = [json.loads(line) for line in f if line.strip()]
    return data

def analyze(data, default_task_group="규칙형"):
    rows = []

    for file_name, records in data.items():
        for record in records:
            llm = {
                json.dumps(x["action"], ensure_ascii=False, sort_keys=True): x
                for x in record["results"]
            }
            engine = {
                json.dumps(x["action"], ensure_ascii=False, sort_keys=True): x
                for x in record["validate"]
            }

            assert set(llm) == set(engine)

            for action in engine:
                rows.append({
                    "model": record["judge_model"],
                    "task_group": record.get("task_group", default_task_group),
                    "sample_id": record.get("sample_id") or record["state_id"],
                    "state_id": record["state_id"],
                    "scene_id": record.get("scene_id"),
                    "action": action,
                    "repeat": record["repeat"],
                    "llm_success": llm[action]["success"],
                    "engine_success": engine[action]["success"]
                })

    actions = pd.DataFrame(rows)
    keys = ["model", "task_group", "sample_id", "action"]

    result = actions.groupby(keys, as_index=False).agg(
        state_id=("state_id", "first"),
        scene_id=("scene_id", "first"),
        repeat_count=("repeat", "size"),
        unique_repeats=("repeat", "nunique"),
        engine_labels=("engine_success", "nunique"),
        engine_success=("engine_success", "first"),
        success_count=("llm_success", "sum")
    )

    assert result["repeat_count"].isin([1, 3]).all()
    assert result["repeat_count"].eq(result["unique_repeats"]).all()
    assert result["engine_labels"].eq(1).all()

    result["prediction"] = result["success_count"] > result["repeat_count"] / 2
    result["correct"] = result["prediction"] == result["engine_success"]
    result["split_2to1"] = (
        result["repeat_count"].eq(3)
        & result["success_count"].isin([1, 2])
    )

    return result

def bootstrap_h1(result, n_boot=5000, seed=42):
    output = []
    rng = np.random.default_rng(seed)

    for (model, task, repeat_count), group in result.groupby(
        ["model", "task_group", "repeat_count"]
    ):
        cluster = group["scene_id"].where(
            group["scene_id"].notna() & group["scene_id"].ne(""),
            group["state_id"]
        )

        stats = group.assign(cluster=cluster).groupby("cluster")["correct"].agg(
            ["sum", "count"]
        )

        sums = stats["sum"].to_numpy()
        counts = stats["count"].to_numpy()
        n = len(stats)

        estimates = np.empty(n_boot)

        for i in range(n_boot):
            idx = rng.integers(0, n, size=n)
            estimates[i] = sums[idx].sum() / counts[idx].sum()

        low, high = np.percentile(estimates, [2.5, 97.5])

        decision = (
            "통과" if low > 0.90
            else "미통과" if high < 0.90
            else "판단 보류"
        )

        output.append({
            "model": model,
            "task_group": task,
            "repeat_count": repeat_count,
            "scene_count": n,
            "action_count": len(group),
            "accuracy_pct": round(group["correct"].mean() * 100, 2),
            "ci_lower_pct": round(low * 100, 2),
            "ci_upper_pct": round(high * 100, 2),
            "H1_decision": decision
        })

    return pd.DataFrame(output)

def save_results(data, output_dir, default_task_group="규칙형"):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    result = analyze(data, default_task_group)
    h1 = bootstrap_h1(result)

    result.to_csv(output_dir / "action_results.csv", index=False, encoding="utf-8-sig")
    h1.to_csv(output_dir / "h1_bootstrap.csv", index=False, encoding="utf-8-sig")

    return result, h1
