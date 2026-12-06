"""Page 7: Evaluation Center — AI, ML, and self-healing benchmark metrics and test results."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from config import get_settings
from dashboard.charts import PLOTLY_CONFIG, evaluation_outcomes_bar
from dashboard.components import render_page_header
from dashboard.context import get_db, get_orchestrator
from engine.evaluation import build_synthetic_scenarios, run_evaluation_suite

orch = get_orchestrator()
db = get_db()
settings = get_settings()
scenario_count = len(build_synthetic_scenarios())

render_page_header(
    "Evaluation Center",
    f"Automated {scenario_count}-scenario synthetic benchmark and ML prediction model validation (isolated from production data).",
    icon=":material/fact_check:",
    tag="BENCHMARK & MODEL VALIDATION",
)

ev_c1, ev_c2 = st.columns(2)
run_offline = ev_c1.button(
    f"Run {scenario_count}-scenario fast benchmark (Offline)",
    type="primary",
    width="stretch",
    icon=":material/play_arrow:",
    key="ev_run_offline",
)
run_live_gemini = ev_c2.button(
    f"Run {scenario_count}-scenario benchmark with Gemini AI",
    width="stretch",
    disabled=not settings.has_valid_gemini_key,
    icon=":material/smart_toy:",
    key="ev_run_live",
)

if run_offline or run_live_gemini:
    prog_bar = st.progress(0, text="Starting synthetic evaluation...")

    def _on_progress(idx: int, total: int, scn_id: str) -> None:
        prog_bar.progress(idx / total, text=f"Running {scn_id} ({idx}/{total})...")

    run_evaluation_suite(
        persist_to_db=db,
        use_live_ai=run_live_gemini,
        progress_callback=_on_progress,
    )
    prog_bar.empty()
    st.success(f"{scenario_count}-scenario evaluation completed and persisted.")
    st.rerun()

# ML Prediction Model Performance
ml_m = orch.predictive_engine.get_ml_model_metrics()
with st.container(border=True):
    st.subheader("ML prediction & Isolation Forest model performance", icon=":material/model_training:", anchor=False)
    with st.grid(4, gap="medium"):
        st.metric("Classifier accuracy", f"{ml_m['classifier_accuracy']}%", border=True, height="stretch")
        st.metric("Classifier precision", f"{ml_m['classifier_precision']}%", border=True, height="stretch")
        st.metric("Classifier F1", f"{ml_m['classifier_f1']}%", border=True, height="stretch")
        st.metric("Isolation Forest recall", f"{ml_m['isolation_forest_anomaly_recall']}%", border=True, height="stretch")
    st.caption(f"Training samples: {ml_m['training_samples']} (DB samples included: {ml_m['db_samples_included']}) | Trained at: {ml_m['trained_at']}")

latest = db.get_latest_evaluation_run()
if not latest:
    st.info(f"Click above to execute the {scenario_count}-scenario benchmark and inspect AI & self-healing KPIs.")
else:
    m = latest["metrics"]
    st.caption(f"Run ID: `{latest['run_id']}` | Timestamp: `{latest['created_at']}` | Total Scenarios: `{latest['total_scenarios']}`")

    with st.grid(3, gap="medium"):
        st.metric("Failure detection precision", f"{m.get('failure_detection_precision', 0.0)}%", border=True, height="stretch")
        st.metric("Failure detection recall", f"{m.get('failure_detection_recall', 0.0)}%", border=True, height="stretch")
        st.metric("Failure detection F1", f"{m.get('failure_detection_f1', 0.0)}%", border=True, height="stretch")

    with st.grid(3, gap="medium"):
        st.metric("Deterministic category accuracy", f"{m.get('deterministic_category_accuracy', 0.0)}%", border=True, height="stretch")
        ai_acc = m.get("ai_root_cause_accuracy", "NOT TESTED")
        st.metric("AI root-cause accuracy", f"{ai_acc}%" if isinstance(ai_acc, (int, float)) else str(ai_acc), border=True, height="stretch")
        st.metric("Evidence grounding rate", f"{m.get('evidence_grounding_validity_rate', 0.0)}%", border=True, height="stretch")

    with st.grid(4, gap="medium"):
        st.metric("Recovery success rate", f"{m['recovery_success_rate']}%", border=True, height="stretch")
        st.metric("False recovery rate", f"{m['false_recovery_rate']}%", border=True, height="stretch")
        st.metric("Mean time to recovery (MTTR)", f"{m['mean_time_to_recovery_ms']} ms", border=True, height="stretch")
        st.metric("Duplicate action rate", f"{m['duplicate_action_rate']}%", border=True, height="stretch")

    with st.container(border=True):
        st.subheader("Measured outcomes across scenarios", icon=":material/bar_chart:", anchor=False)
        st.plotly_chart(
            evaluation_outcomes_bar(latest["results"]),
            config=PLOTLY_CONFIG,
            alt="Evaluation benchmark outcomes grouped by scenario category",
        )

    st.subheader("Scenario-by-scenario test results", icon=":material/table_view:", anchor=False)
    st.dataframe(pd.DataFrame(latest["results"]), hide_index=True, alt="Detailed evaluation scenario test results")
