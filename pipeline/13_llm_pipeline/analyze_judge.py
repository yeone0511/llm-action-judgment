import argparse
import json
import re
import sys
from pathlib import Path
from collections import defaultdict
import pandas as pd
import matplotlib.pyplot as plt
import numpy as np

VALID_FAIL_REASONS = {
    "door_locked", "door_closed", "container_closed", "wrong_key",
    "too_far", "hand_full", "too_heavy", "too_big", "path_blocked", "goal_not_met"
}
GEOMETRY_REASONS = {"too_big", "path_blocked"}

def parse_level(data):
    """JSON 데이터에서 레벨(L1, L2, L3) 정보 추출"""
    if "level" in data and data["level"] is not None:
        lvl = str(data["level"])
        return lvl if lvl.startswith("L") else f"L{lvl}"
    
    ep_id = str(data.get("episode_id", ""))
    match = re.search(r"L[1-3]", ep_id)
    if match:
        return match.group(0)
    
    return "Unknown"

def load_rejudge_data(filepaths):
    records = []
    consistency_data = defaultdict(list)
    performance_data = []

    for filepath in filepaths:
        path = Path(filepath)
        if not path.exists():
            print(f"⚠️ 파일을 찾을 수 없습니다: {path}")
            continue
            
        model_name = path.stem.replace("rejudge_", "")
        
        with open(path, 'r', encoding='utf-8') as f:
            for line_idx, line in enumerate(f):
                if not line.strip(): continue
                data = json.loads(line)
                
                model = data.get("model", model_name)
                level = parse_level(data)
                
                repeat = data.get("repeat", 0)
                state_id = data.get("state_id", f"{data.get('episode_id', 'ep')}_step{data.get('step', line_idx)}")
                latency = data.get("latency_ms", None)
                tokens = data.get("tokens", data.get("usage", {}).get("total_tokens", None))
                
                if repeat == 0 and (latency is not None or tokens is not None):
                    performance_data.append({"model": model, "latency_ms": latency, "tokens": tokens})

                validate_map = {v["action"]: v for v in data.get("validate", [])}
                results_map = {r["action"]: r for r in data.get("results", [])}

                consistency_data[(model, state_id)].append(results_map)

                for action, v_res in validate_map.items():
                    e_success = v_res.get("success")
                    e_reason = v_res.get("fail_reason")
                    
                    r_res = results_map.get(action)
                    missing = r_res is None
                    
                    l_success = r_res.get("success") if r_res else None
                    l_reason = r_res.get("fail_reason") if r_res else None
                    
                    format_error = False
                    if not missing and l_success is False:
                        if l_reason not in VALID_FAIL_REASONS:
                            format_error = True

                    records.append({
                        "model": model,
                        "level": level,
                        "repeat": repeat,
                        "action": action,
                        "e_success": e_success,
                        "e_reason": e_reason,
                        "l_success": l_success,
                        "l_reason": l_reason,
                        "missing": missing,
                        "format_error": format_error,
                        "rule_type": "Geometry" if e_reason in GEOMETRY_REASONS else "Rule"
                    })
    
    return pd.DataFrame(records), consistency_data, pd.DataFrame(performance_data)

def calculate_consistency(consistency_data):
    """동일 상태에 대한 반복 판정(repeat) 시 판정이 변한 비율 계산"""
    results = []
    models = {k[0] for k in consistency_data.keys()}
    
    for model in models:
        model_states = {k: v for k, v in consistency_data.items() if k[0] == model}
        total_actions = 0
        inconsistent_actions = 0
        
        for (m, state_id), responses in model_states.items():
            if len(responses) <= 1: continue
            
            all_actions = set()
            for resp in responses:
                all_actions.update(resp.keys())
            
            for action in all_actions:
                total_actions += 1
                first_resp = responses[0].get(action)
                first_tuple = (first_resp.get("success"), first_resp.get("fail_reason")) if first_resp else None
                
                is_changed = False
                for resp in responses[1:]:
                    r = resp.get(action)
                    r_tuple = (r.get("success"), r.get("fail_reason")) if r else None
                    if r_tuple != first_tuple:
                        is_changed = True
                        break
                
                if is_changed:
                    inconsistent_actions += 1
                    
        rate = (inconsistent_actions / total_actions * 100) if total_actions > 0 else 0
        results.append({"model": model, "Inconsistency_Rate(%)": round(rate, 2)})
        
    if not results:
        return pd.DataFrame()
    return pd.DataFrame(results).set_index("model")

def plot_charts(full_summary):
    """모델 간 주요 성능 비교 차트 생성"""
    models = full_summary.index.tolist()
    
    fig, ax = plt.subplots(figsize=(10, 5))
    x = np.arange(len(models))
    width = 0.2

    if "Success_Match_Rate(%)" in full_summary.columns:
        ax.bar(x - width*1.5, full_summary["Success_Match_Rate(%)"], width, label='Success Match Rate (%)', color='#1f77b4')
    if "Reason_Match_Rate(%)" in full_summary.columns:
        ax.bar(x - width*0.5, full_summary["Reason_Match_Rate(%)"], width, label='Reason Match Rate (%)', color='#ff7f0e')
    if "Miss_Rate(%)" in full_summary.columns:
        ax.bar(x + width*0.5, full_summary["Miss_Rate(%)"], width, label='Miss Rate (%)', color='#2ca02c')
    if "Over_Judgment_Rate(%)" in full_summary.columns:
        ax.bar(x + width*1.5, full_summary["Over_Judgment_Rate(%)"], width, label='Over-judgment Rate (%)', color='#d62728')

    ax.set_ylabel('Percentage (%)')
    ax.set_title('LLM Evaluator Performance Comparison')
    ax.set_xticks(x)
    ax.set_xticklabels(models, rotation=15 if len(models)>2 else 0)
    ax.legend()
    ax.grid(axis='y', linestyle='--', alpha=0.7)
    plt.tight_layout()
    
    chart_path = "judge_analysis_chart.png"
    plt.savefig(chart_path, dpi=300)
    plt.close()
    print(f"📊 비교 차트 이미지가 '{chart_path}' 파일로 저장되었습니다.")

def analyze_and_print(df, consistency_df, perf_df):
    if df.empty:
        print("\n❌ 분석할 데이터가 없습니다.")
        return

    df_main = df[df["repeat"] == 0].copy()
    
    df_main["success_match"] = df_main["e_success"] == df_main["l_success"]
    df_main["reason_match"] = (~df_main["e_success"]) & (~df_main["l_success"]) & (df_main["e_reason"] == df_main["l_reason"])
    df_main["miss"] = (~df_main["e_success"]) & (df_main["l_success"] == True)
    df_main["over_judgment"] = (df_main["e_success"]) & (df_main["l_success"] == False)

    print("\n" + "="*60)
    print(" 📊 판정관(Evaluator) 분석 결과 요약")
    print("="*60)

    # 1. 모델별 전체 주/보조 지표
    overall = df_main.groupby("model").agg(
        Success_Match_Rate=("success_match", lambda x: x.mean() * 100),
        Reason_Match_Rate=("reason_match", lambda x: x.sum() / len(x[~df_main.loc[x.index, "e_success"]]) * 100 if len(x[~df_main.loc[x.index, "e_success"]]) > 0 else 0)
    ).round(2)
    print("\n[1. 모델별 전체 일치율 (주/보조 지표)]")
    print(overall.to_string())

    # 2. Miss vs Over-judgment Rate (H1)
    error_rates = df_main.groupby("model").agg(
        Miss_Rate=("miss", lambda x: x.sum() / len(x[~df_main.loc[x.index, "e_success"]]) * 100 if len(x[~df_main.loc[x.index, "e_success"]]) > 0 else 0),
        Over_Judgment_Rate=("over_judgment", lambda x: x.sum() / len(x[df_main.loc[x.index, "e_success"]]) * 100 if len(x[df_main.loc[x.index, "e_success"]]) > 0 else 0)
    ).round(2)
    print("\n[2. Miss Rate vs Over-judgment Rate (H1)]")
    print(" - Miss: 엔진 불가능 -> LLM 가능")
    print(" - Over-judgment: 엔진 가능 -> LLM 불가능")
    print(error_rates.to_string())

    # 3. 레벨별 Miss Rate (H2)
    level_miss = df_main.groupby(["model", "level"]).apply(
        lambda x: x["miss"].sum() / len(x[~x["e_success"]]) * 100 if len(x[~x["e_success"]]) > 0 else 0
    ).unstack().round(2)
    print("\n[3. 레벨별 Miss Rate (H2)]")
    print(level_miss.to_string())

    # 4. 규칙 vs 기하(Geometry) 판정 일치율
    rule_geom = df_main[~df_main["e_success"]].pivot_table(
        index="model", columns="rule_type", values="success_match", aggfunc=lambda x: x.mean() * 100
    ).round(2)
    print("\n[4. 판정 종류별 일치율 (규칙 vs 기하)]")
    print(rule_geom.to_string())

    # 5. 엔진 fail_reason 별 정확도
    reason_acc = df_main[~df_main["e_success"]].pivot_table(
        index="model", columns="e_reason", values="reason_match", aggfunc=lambda x: x.mean() * 100
    ).round(2).fillna("-")
    print("\n[5. 엔진 실패 사유(fail_reason)별 정확도]")
    print(reason_acc.to_string())

    # 6. 레벨별 일치율
    level_match = df_main.groupby(["model", "level"]).apply(
        lambda x: x["success_match"].mean() * 100
    ).unstack().round(2)
    print("\n[6. 레벨별 일치율]")
    print(level_match.to_string())

    # 7. 혼동표
    print("\n[7. 혼동표 (엔진 vs LLM)]")
    for model in df_main["model"].unique():
        print(f"\n* Model: {model}")
        cm = pd.crosstab(df_main[df_main["model"]==model]["e_success"], df_main[df_main["model"]==model]["l_success"], 
                         rownames=['Engine'], colnames=['LLM'])
        print(cm.to_string())

    # 8. 응답 누락 및 형식 오류 개수
    error_counts = df_main.groupby("model").agg(
        Missing_Count=("missing", "sum"),
        Format_Error_Count=("format_error", "sum")
    )
    print("\n[8. 응답 누락 및 형식 오류 개수]")
    print(error_counts.to_string())

    # 9. 일관성
    print("\n[9. 판정 변덕(일관성 결여) 비율]")
    print(consistency_df.to_string() if not consistency_df.empty else " - 반복 판정(repeat) 데이터가 없어 계산 불가")

    # 10. 비용 및 시간
    print("\n[10. 평균 응답 시간 및 토큰 (repeat=0 기준)]")
    perf_summary = pd.DataFrame()
    if not perf_df.empty:
        perf_summary = perf_df.groupby("model").mean().round(1)
        print(perf_summary.to_string())
    else:
        print(" - 기록된 latency_ms 또는 tokens 데이터가 없습니다.")

    # 모든 지표를 모델별 가로 행으로 통합 수집하여 CSV 저장
    summary_rows = []
    levels = sorted(df_main["level"].unique())
    fail_reasons = sorted(df_main[~df_main["e_success"]]["e_reason"].dropna().unique())

    for model in df_main["model"].unique():
        m_df = df_main[df_main["model"] == model]
        e_fail = m_df[~m_df["e_success"]]
        e_succ = m_df[m_df["e_success"]]

        row = {"model": model}

        # 1. 전체 주/보조 지표
        row["Success_Match_Rate(%)"] = round(m_df["success_match"].mean() * 100, 2)
        row["Reason_Match_Rate(%)"] = round(m_df["reason_match"].sum() / len(e_fail) * 100, 2) if len(e_fail) > 0 else 0

        # 2. Miss & Over-judgment Rate (H1)
        row["Miss_Rate(%)"] = round(m_df["miss"].sum() / len(e_fail) * 100, 2) if len(e_fail) > 0 else 0
        row["Over_Judgment_Rate(%)"] = round(m_df["over_judgment"].sum() / len(e_succ) * 100, 2) if len(e_succ) > 0 else 0

        # 3. 레벨별 Miss Rate (H2)
        for lvl in levels:
            lvl_df = m_df[m_df["level"] == lvl]
            lvl_fail = lvl_df[~lvl_df["e_success"]]
            row[f"Miss_Rate_{lvl}(%)"] = round(lvl_df["miss"].sum() / len(lvl_fail) * 100, 2) if len(lvl_fail) > 0 else "-"

        # 4. 레벨별 일치율
        for lvl in levels:
            lvl_df = m_df[m_df["level"] == lvl]
            row[f"Match_Rate_{lvl}(%)"] = round(lvl_df["success_match"].mean() * 100, 2) if len(lvl_df) > 0 else "-"

        # 5. 규칙 vs 기하
        for rtype in ["Geometry", "Rule"]:
            r_df = e_fail[e_fail["rule_type"] == rtype]
            row[f"{rtype}_Match_Rate(%)"] = round(r_df["success_match"].mean() * 100, 2) if len(r_df) > 0 else "-"

        # 6. fail_reason 별 정확도
        for reason in fail_reasons:
            r_reason_df = e_fail[e_fail["e_reason"] == reason]
            row[f"Acc_{reason}(%)"] = round(r_reason_df["reason_match"].mean() * 100, 2) if len(r_reason_df) > 0 else "-"

        # 7. 혼동표
        row["CM_TN(EF_LF)"] = len(m_df[(~m_df["e_success"]) & (~m_df["l_success"])])
        row["CM_FP(EF_LT_Miss)"] = len(m_df[(~m_df["e_success"]) & (m_df["l_success"] == True)])
        row["CM_FN(ET_LF_Over)"] = len(m_df[(m_df["e_success"]) & (~m_df["l_success"])])
        row["CM_TP(ET_LT)"] = len(m_df[(m_df["e_success"]) & (m_df["l_success"] == True)])

        # 8. 에러 개수
        row["Missing_Count"] = int(m_df["missing"].sum())
        row["Format_Error_Count"] = int(m_df["format_error"].sum())

        # 9. 일관성
        if not consistency_df.empty and model in consistency_df.index:
            row["Inconsistency_Rate(%)"] = consistency_df.loc[model, "Inconsistency_Rate(%)"]
        else:
            row["Inconsistency_Rate(%)"] = "-"

        # 10. 평균 토큰 및 latency
        if not perf_summary.empty and model in perf_summary.index:
            row["Avg_Latency_ms"] = perf_summary.loc[model, "latency_ms"] if "latency_ms" in perf_summary.columns else "-"
            row["Avg_Tokens"] = perf_summary.loc[model, "tokens"] if "tokens" in perf_summary.columns else "-"
        else:
            row["Avg_Latency_ms"] = "-"
            row["Avg_Tokens"] = "-"

        summary_rows.append(row)

    full_summary = pd.DataFrame(summary_rows).set_index("model")

    output_path = "judge_analysis_report.csv"
    full_summary.to_csv(output_path, encoding='utf-8-sig')
    print(f"\n✅ 모델별 수치 비교 통합 CSV: '{output_path}' 파일로 저장되었습니다.")

    plot_charts(full_summary)

def main():
    parser = argparse.ArgumentParser(description="LLM 판정관 재판정 결과 분석 스크립트")
    parser.add_argument("files", nargs="+", help="분석할 재판정 jsonl 파일 경로들 (여러 개 입력 가능)")
    args = parser.parse_args()

    df, consistency_data, perf_df = load_rejudge_data(args.files)
    consistency_df = calculate_consistency(consistency_data)
    analyze_and_print(df, consistency_df, perf_df)

if __name__ == "__main__":
    main()