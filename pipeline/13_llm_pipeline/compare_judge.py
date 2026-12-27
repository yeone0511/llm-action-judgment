import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
import pandas as pd


def detect_task_info(sample_id: str, explicit_group: str | None = None) -> tuple[str, str]:
    """ID 접두어(st_, dy_, dm_)로 세부 유형과 과제 그룹을 판별"""
    sid = str(sample_id or "").lower()
    if sid.startswith("st_") or "_st_" in sid:
        return "st", "계산형"
    if sid.startswith("dy_") or "_dy_" in sid:
        return "dy", "충돌형"
    if sid.startswith("dm_") or "_dm_" in sid:
        return "dm", "충돌형"
    if explicit_group in {"계산형", "충돌형", "규칙형"}:
        return ("rule" if explicit_group == "규칙형" else "physics"), explicit_group
    return "rule", "규칙형"


def compute_outcome_changed(sub_type: str, is_success: bool | None) -> bool | str:
    """물체가 무너지거나 넘어졌으면 True (규칙형 및 판정 누락은 빈칸)"""
    if is_success is None:
        return ""
    if sub_type == "st":  # 쌓기: 실패(False)면 무너짐(True)
        return not bool(is_success)
    if sub_type in {"dy", "dm"}:  # 굴리기·도미노: 성공(True)이면 넘어짐/충돌변화(True)
        return bool(is_success)
    return ""  # 규칙형: 빈칸


def extract_id(data: dict, fallback_idx: int) -> str:
    for key in ("sample_id", "scene_id", "task_id", "state_id", "id", "episode_id"):
        if data.get(key) is not None:
            return str(data[key])
    return f"row_{fallback_idx}"


def extract_llm_bool(data: dict) -> bool | None:
    """다양한 출력 포맷에서 LLM의 최종 boolean 판정값 추출"""
    if isinstance(data.get("majority_is_success"), bool):
        return data["majority_is_success"]
    if isinstance(data.get("llm_is_success"), bool):
        return data["llm_is_success"]
    if isinstance(data.get("is_success"), bool):
        return data["is_success"]
    for res_key in ("majority_results", "results"):
        res = data.get(res_key)
        if isinstance(res, dict) and isinstance(res.get("is_success"), bool):
            return res["is_success"]
        if isinstance(res, list) and len(res) == 1 and isinstance(res[0].get("success"), bool):
            return res[0]["success"]
    return None


def extract_consistency_pct(data: dict) -> float | None:
    """_majority.jsonl에 기록된 일관성 수치를 백분율(0~100)로 추출"""
    raw = data.get("majority_consistency")
    if raw is None:
        raw = data.get("consistency")
    if isinstance(raw, (int, float)):
        val = float(raw)
        return round(val * 100.0 if val <= 1.0 else val, 2)
    return None


def load_records(filepaths: list[str]) -> tuple[pd.DataFrame, dict]:
    rows = []
    repeat_votes = defaultdict(list)  # (model, item_key) -> list[bool]

    for fp in filepaths:
        path = Path(fp)
        if not path.exists():
            print(f"파일을 찾을 수 없습니다: {path}")
            continue

        inferred_model = re.sub(r"^(?:rejudge|rule|phys)_|(?:_low|_medium|_high)?_majority$", "", path.stem)

        with open(path, "r", encoding="utf-8") as f:
            for idx, line in enumerate(f):
                if not line.strip():
                    continue
                data = json.loads(line)

                fp_top = data.get("filter_passed")
                fp_eng = data.get("engine_result", {}).get("filter_passed") if isinstance(data.get("engine_result"), dict) else None
                if (fp_top is not None and fp_top is not True) or (fp_eng is not None and fp_eng is not True):
                    continue

                model = data.get("judge_model") or data.get("model") or inferred_model
                sample_id = extract_id(data, idx)
                sub_type, task_group = detect_task_info(sample_id, data.get("task_group"))
                repeat = data.get("repeat")
                k_repeats = data.get("k_repeats") or data.get("repeats")
                cons_pct = extract_consistency_pct(data)

                # 1) 물리형 단건 구조 (engine_result.is_success, fallen_count는 무시)
                if "engine_result" in data and isinstance(data["engine_result"], dict):
                    e_succ = data["engine_result"].get("is_success")
                    if not isinstance(e_succ, bool):
                        continue
                    l_succ = extract_llm_bool(data)

                    if repeat is not None and l_succ is not None:
                        repeat_votes[(model, sample_id)].append(l_succ)

                    rows.append({
                        "model": model,
                        "sample_id": sample_id,
                        "sub_type": sub_type,
                        "task_group": task_group,
                        "repeat": repeat if repeat is not None else -1,
                        "k_repeats": k_repeats,
                        "e_success": e_succ,
                        "l_success": l_succ,
                        "engine_outcome_changed": compute_outcome_changed(sub_type, e_succ),
                        "llm_outcome_changed": compute_outcome_changed(sub_type, l_succ),
                        "consistency(%)": cons_pct,
                        "tokens": data.get("tokens"),
                        "cost_usd": data.get("cost_usd"),
                        "latency_ms": data.get("latency_ms"),
                    })

                # 2) 규칙형 다중 액션 구조 (validate 리스트 + majority_results / results 모두 지원)
                elif "validate" in data and isinstance(data["validate"], list):
                    raw_results = data.get("majority_results")
                    if not isinstance(raw_results, list):
                        raw_results = data.get("results", [])

                    results_map = {
                        r["action"]: r.get("success")
                        for r in raw_results
                        if isinstance(r, dict) and "action" in r
                    }
                    for v in data["validate"]:
                        action = v.get("action")
                        e_succ = v.get("success")
                        if not isinstance(e_succ, bool):
                            continue
                        l_succ = results_map.get(action)
                        item_key = f"{sample_id}::{action}"

                        if repeat is not None and isinstance(l_succ, bool):
                            repeat_votes[(model, item_key)].append(l_succ)

                        rows.append({
                            "model": model,
                            "sample_id": item_key,
                            "sub_type": sub_type,
                            "task_group": task_group,
                            "repeat": repeat if repeat is not None else -1,
                            "k_repeats": k_repeats,
                            "e_success": e_succ,
                            "l_success": l_succ if isinstance(l_succ, bool) else None,
                            "engine_outcome_changed": "",
                            "llm_outcome_changed": "",
                            "consistency(%)": cons_pct,
                            "tokens": data.get("tokens"),
                            "cost_usd": data.get("cost_usd"),
                            "latency_ms": data.get("latency_ms"),
                        })

    return pd.DataFrame(rows), repeat_votes


def aggregate_majority_if_needed(df: pd.DataFrame, repeat_votes: dict) -> pd.DataFrame:
    """raw repeat 파일이 들어온 경우 다수결(majority)로 1행씩 축약하고 일관성 계산"""
    if df.empty:
        return df

    has_repeats = (df["repeat"] >= 0).any()
    if not has_repeats:
        return df.copy()

    records = []
    grouped = df.groupby(["model", "sample_id", "sub_type", "task_group"], sort=False)
    for (model, sample_id, sub_type, task_group), g in grouped:
        e_succ = bool(g["e_success"].iloc[0])
        votes = repeat_votes.get((model, sample_id), [])
        if votes:
            cnt = Counter(votes)
            top_val, top_cnt = cnt.most_common(1)[0]
            l_succ = top_val
            consistency = round(top_cnt / len(votes) * 100, 2)
            k_rep = len(votes)
        else:
            l_succ = None
            consistency = None
            k_rep = 0

        records.append({
            "model": model,
            "sample_id": sample_id,
            "sub_type": sub_type,
            "task_group": task_group,
            "k_repeats": k_rep,
            "e_success": e_succ,
            "l_success": l_succ,
            "engine_outcome_changed": compute_outcome_changed(sub_type, e_succ),
            "llm_outcome_changed": compute_outcome_changed(sub_type, l_succ),
            "consistency(%)": consistency,
            "tokens": g["tokens"].dropna().sum() if g["tokens"].notna().any() else None,
            "cost_usd": g["cost_usd"].dropna().sum() if g["cost_usd"].notna().any() else None,
            "latency_ms": round(g["latency_ms"].dropna().mean(), 1) if g["latency_ms"].notna().any() else None,
        })
    return pd.DataFrame(records)


def summarize_metrics(df: pd.DataFrame) -> pd.DataFrame:
    """모델별 × 과제 그룹별(전체 포함) 정확도, 거짓 성공, 거짓 실패, H2 변화 과대/과소 요약"""
    summary_rows = []
    models = df["model"].unique().tolist()
    groups = ["전체"] + [g for g in ["규칙형", "계산형", "충돌형"] if g in df["task_group"].unique()]

    for model in models:
        m_df = df[df["model"] == model]
        for grp in groups:
            sub = m_df if grp == "전체" else m_df[m_df["task_group"] == grp]
            valid = sub[sub["l_success"].notna()]
            n_total = len(sub)
            n_valid = len(valid)
            if n_valid == 0:
                continue

            e_succ = valid["e_success"].astype(bool)
            l_succ = valid["l_success"].astype(bool)

            acc = (e_succ == l_succ).mean() * 100
            # 거짓 성공: 엔진 실패(False) - LLM 성공(True)
            e_fail_cnt = (~e_succ).sum()
            false_succ_cnt = ((~e_succ) & l_succ).sum()
            false_succ_rate = (false_succ_cnt / e_fail_cnt * 100) if e_fail_cnt > 0 else None

            # 거짓 실패: 엔진 성공(True) - LLM 실패(False)
            e_succ_cnt = e_succ.sum()
            false_fail_cnt = (e_succ & (~l_succ)).sum()
            false_fail_rate = (false_fail_cnt / e_succ_cnt * 100) if e_succ_cnt > 0 else None

            # H2 오류 방향 (물리형: outcome_changed가 bool인 행만 대상)
            phys = valid[valid["engine_outcome_changed"].isin([True, False]) & valid["llm_outcome_changed"].isin([True, False])]
            over_change_cnt = over_change_rate = under_change_cnt = under_change_rate = None
            if len(phys) > 0:
                e_chg = phys["engine_outcome_changed"].astype(bool)
                l_chg = phys["llm_outcome_changed"].astype(bool)
                no_chg_cnt = (~e_chg).sum()
                chg_cnt = e_chg.sum()
                over_change_cnt = int(((~e_chg) & l_chg).sum())
                under_change_cnt = int((e_chg & (~l_chg)).sum())
                over_change_rate = round(over_change_cnt / no_chg_cnt * 100, 2) if no_chg_cnt > 0 else None
                under_change_rate = round(under_change_cnt / chg_cnt * 100, 2) if chg_cnt > 0 else None

            # 반복(k > 1)이 기록된 경우 해당 행만 우선 계산, 없으면 전체 유효 consistency 평균
            rep_sub = valid[valid["k_repeats"].fillna(0) > 1] if "k_repeats" in valid.columns else pd.DataFrame()
            cons_series = rep_sub["consistency(%)"].dropna() if len(rep_sub) > 0 else valid["consistency(%)"].dropna()

            summary_rows.append({
                "model": model,
                "task_group": grp,
                "n_valid": n_valid,
                "n_missing": n_total - n_valid,
                "accuracy(%)": round(acc, 2),
                "false_success_cnt": int(false_succ_cnt),
                "false_success_rate(%)": round(false_succ_rate, 2) if false_succ_rate is not None else "-",
                "false_failure_cnt": int(false_fail_cnt),
                "false_failure_rate(%)": round(false_fail_rate, 2) if false_fail_rate is not None else "-",
                "over_change_cnt(H2_과대)": over_change_cnt if over_change_cnt is not None else "-",
                "over_change_rate(%)": round(over_change_rate, 2) if over_change_rate is not None else "-",
                "under_change_cnt(H2_과소)": under_change_cnt if under_change_cnt is not None else "-",
                "under_change_rate(%)": round(under_change_rate, 2) if under_change_rate is not None else "-",
                "avg_consistency(%)": round(cons_series.mean(), 2) if len(cons_series) > 0 else "-",
            })

    return pd.DataFrame(summary_rows)


def main():
    parser = argparse.ArgumentParser(description="엔진 정답 vs LLM 판정 비교 스크립트 (규칙형·계산형·충돌형 통합)")
    parser.add_argument("files", nargs="+", help="비교할 판정 결과 jsonl 파일 경로들")
    parser.add_argument("--out-dir", default=".", help="결과 CSV 저장 폴더 (기본: 현재 폴더)")
    args = parser.parse_args()

    raw_df, repeat_votes = load_records(args.files)
    if raw_df.empty:
        print("분석 가능한 유효 행(filter_passed=True)이 없습니다.")
        return

    detail_df = aggregate_majority_if_needed(raw_df, repeat_votes)
    detail_df["is_correct"] = detail_df["e_success"] == detail_df["l_success"]

    def _error_dir(row):
        ec, lc = row["engine_outcome_changed"], row["llm_outcome_changed"]
        if ec not in (True, False) or lc not in (True, False):
            return ""
        if not ec and lc:
            return "변화 과대"
        if ec and not lc:
            return "변화 과소"
        return "일치"

    detail_df["h2_error_direction"] = detail_df.apply(_error_dir, axis=1)
    summary_df = summarize_metrics(detail_df)

    print("\n" + "=" * 72)
    print(" [1] 모델별 · 과제 그룹별 정확도 / 거짓 성공 / 거짓 실패 / H2 오류 방향 요약")
    print("=" * 72)
    print(summary_df.to_string(index=False))

    print("\n" + "=" * 72)
    print(" [2] 장면별 상세 비교표 (상위 20행 미리보기)")
    print("=" * 72)
    preview_cols = [
        "model", "sample_id", "task_group", "e_success", "l_success",
        "is_correct", "engine_outcome_changed", "llm_outcome_changed", "h2_error_direction"
    ]
    print(detail_df[preview_cols].head(20).to_string(index=False))

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    detail_csv = out_dir / "judge_detail_table.csv"
    summary_csv = out_dir / "judge_summary_by_group.csv"

    detail_df.to_csv(detail_csv, index=False, encoding="utf-8-sig")
    summary_df.to_csv(summary_csv, index=False, encoding="utf-8-sig")
    print(f"\n저장 완료:\n - 상세 결과표: {detail_csv}\n - 그룹별 요약표: {summary_csv}")


if __name__ == "__main__":
    main()