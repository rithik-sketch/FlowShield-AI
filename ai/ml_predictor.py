"""Machine-learning workflow anomaly detection (Isolation Forest) and risk scoring."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import numpy as np
from sklearn.ensemble import IsolationForest, RandomForestClassifier
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score
from sklearn.model_selection import train_test_split

from database import DatabaseManager

FEATURE_NAMES = [
    "quantity",
    "order_value",
    "stock_ratio",
    "has_email",
    "has_address",
    "customer_verified",
    "historical_failure_rate",
    "avg_step_duration_ms",
    "retry_count",
]


@dataclass(frozen=True)
class MLPredictionResult:
    """Structured ML prediction output for workflow risk scoring and anomaly detection."""

    risk_score: float  # 0.0 to 100.0
    failure_probability: float  # 0.0 to 1.0
    risk_level: str  # LOW | MEDIUM | HIGH | CRITICAL
    is_anomaly: bool
    anomaly_score: float  # higher = more anomalous (0.0 to 1.0 normalized)
    top_risk_factors: list[str]
    model_source: str


def _build_baseline_training_set(seed: int = 42) -> tuple[np.ndarray, np.ndarray]:
    """Build a deterministic baseline telemetry matrix for cold-start ML training."""
    rng = np.random.default_rng(seed)
    rows: list[list[float]] = []
    labels: list[int] = []

    # Healthy baseline samples (label = 0)
    for _ in range(120):
        qty = float(rng.integers(1, 6))
        unit_price = float(rng.choice([199.0, 249.0, 499.0, 999.0, 1299.0]))
        val = qty * unit_price
        stock_ratio = float(rng.uniform(0.05, 0.45))
        hist_rate = float(rng.uniform(0.0, 0.12))
        dur_ms = float(rng.uniform(4.0, 65.0))
        rows.append([qty, val, stock_ratio, 1.0, 1.0, 1.0, hist_rate, dur_ms, 0.0])
        labels.append(0)

    # Failure / anomalous samples (label = 1)
    for _ in range(80):
        mode = int(rng.integers(0, 4))
        if mode == 0:
            # Missing customer data or unverified customer
            qty = float(rng.integers(1, 5))
            val = qty * 499.0
            rows.append([qty, val, 0.2, float(rng.integers(0, 2)), float(rng.integers(0, 2)), float(rng.integers(0, 2)), 0.35, 30.0, 0.0])
        elif mode == 1:
            # Inventory shortage / excessive quantity
            qty = float(rng.integers(12, 60))
            val = qty * float(rng.choice([999.0, 1299.0, 4500.0]))
            rows.append([qty, val, float(rng.uniform(1.1, 4.0)), 1.0, 1.0, 1.0, 0.25, 45.0, 1.0])
        elif mode == 2:
            # High latency / transient outage & retries
            qty = float(rng.integers(1, 6))
            val = qty * 1299.0
            rows.append([qty, val, 0.3, 1.0, 1.0, 1.0, float(rng.uniform(0.35, 0.9)), float(rng.uniform(180.0, 950.0)), float(rng.integers(1, 4))])
        else:
            # Negative or invalid quantity anomaly
            qty = float(rng.choice([-3.0, -1.0, 0.0]))
            rows.append([qty, 0.0, 0.0, 1.0, 1.0, 1.0, 0.4, 15.0, 0.0])
        labels.append(1)

    return np.asarray(rows, dtype=float), np.asarray(labels, dtype=int)


_BASELINE_FIT_CACHE: dict[str, Any] = {}


class WorkflowMLPredictor:
    """Combines Isolation Forest anomaly detection with RandomForest failure-risk scoring."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.iso_forest = IsolationForest(
            n_estimators=50,
            contamination=0.15,
            random_state=42,
        )
        self.classifier = RandomForestClassifier(
            n_estimators=50,
            max_depth=6,
            random_state=42,
        )
        self._trained = False
        self._last_metrics: dict[str, Any] = {}

    def extract_features(
        self,
        payload: dict[str, Any],
        *,
        duration_ms: float = 20.0,
        retry_count: int = 0,
        hist_rate_override: float | None = None,
    ) -> np.ndarray:
        """Extract numeric feature vector for a workflow payload and execution context."""
        sku = str(payload.get("sku") or "").strip().upper()
        item = self.db.get_inventory_item(sku) if sku else None
        raw_qty = payload.get("quantity", 1)
        qty = float(raw_qty) if isinstance(raw_qty, (int, float)) and not isinstance(raw_qty, bool) else 0.0
        unit_price = float(item["unit_price"]) if item else 0.0
        order_value = max(0.0, qty * unit_price)

        if item and qty > 0:
            total_stock = max(1, int(item["primary_stock"]) + int(item["backup_stock"]))
            stock_ratio = qty / float(total_stock)
        elif qty <= 0 or not item:
            stock_ratio = 2.5
        else:
            stock_ratio = 0.2

        email_ok = 1.0 if str(payload.get("customer_email") or "").strip() else 0.0
        addr_ok = 1.0 if str(payload.get("shipping_address") or "").strip() else 0.0

        cid = str(payload.get("customer_id") or "").strip()
        cust = self.db.get_customer(cid) if cid else None
        cust_verified = 1.0 if (cust and cust["status"] == "ACTIVE" and cust["verified"] == 1) else 0.0

        if hist_rate_override is not None:
            hist_rate = hist_rate_override
        else:
            all_wfs = self.db.list_workflows(include_eval=False, limit=100)
            all_fails = self.db.list_failures(include_eval=False)
            hist_rate = (len(all_fails) / len(all_wfs)) if all_wfs else 0.05

        return np.array(
            [
                qty,
                order_value,
                stock_ratio,
                email_ok,
                addr_ok,
                cust_verified,
                min(1.0, hist_rate),
                float(duration_ms),
                float(retry_count),
            ],
            dtype=float,
        )

    def fit(self) -> dict[str, Any]:
        """Fit IsolationForest on healthy baseline + DB and RandomForest on labeled history."""
        db_wfs = self.db.list_workflows(include_eval=False, limit=150)
        if not db_wfs and "metrics" in _BASELINE_FIT_CACHE:
            self.iso_forest = _BASELINE_FIT_CACHE["iso_forest"]
            self.classifier = _BASELINE_FIT_CACHE["classifier"]
            self._last_metrics = dict(_BASELINE_FIT_CACHE["metrics"])
            self._trained = True
            return self._last_metrics

        X_base, y_base = _build_baseline_training_set()

        extra_X: list[np.ndarray] = []
        extra_y: list[int] = []
        if db_wfs:
            db_fails = self.db.list_failures(include_eval=False)
            hist_rate = len(db_fails) / len(db_wfs)
            for wf in db_wfs:
                feats = self.extract_features(
                    wf.get("payload", {}),
                    duration_ms=float(wf.get("total_duration_ms") or 20.0),
                    retry_count=0,
                    hist_rate_override=hist_rate,
                )
                is_fail = 1 if wf["status"] != "SUCCESS" else 0
                extra_X.append(feats)
                extra_y.append(is_fail)

        if extra_X:
            X = np.vstack([X_base, np.asarray(extra_X, dtype=float)])
            y = np.concatenate([y_base, np.asarray(extra_y, dtype=int)])
        else:
            X, y = X_base, y_base

        X_normal = X[y == 0]
        self.iso_forest.fit(X_normal if len(X_normal) >= 10 else X)

        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=0.25, random_state=42, stratify=y
        )
        self.classifier.fit(X_train, y_train)
        y_pred = self.classifier.predict(X_test)
        iso_pred = (self.iso_forest.predict(X_test) == -1).astype(int)

        self._trained = True
        self._last_metrics = {
            "training_samples": int(len(X)),
            "db_samples_included": int(len(extra_X)),
            "classifier_accuracy": round(float(accuracy_score(y_test, y_pred)) * 100.0, 1),
            "classifier_precision": round(float(precision_score(y_test, y_pred, zero_division=0)) * 100.0, 1),
            "classifier_recall": round(float(recall_score(y_test, y_pred, zero_division=0)) * 100.0, 1),
            "classifier_f1": round(float(f1_score(y_test, y_pred, zero_division=0)) * 100.0, 1),
            "isolation_forest_anomaly_recall": round(
                float(recall_score(y_test, iso_pred, zero_division=0)) * 100.0, 1
            ),
            "trained_at": datetime.now(timezone.utc).isoformat(),
        }
        if not db_wfs:
            _BASELINE_FIT_CACHE["iso_forest"] = self.iso_forest
            _BASELINE_FIT_CACHE["classifier"] = self.classifier
            _BASELINE_FIT_CACHE["metrics"] = dict(self._last_metrics)
        return self._last_metrics

    def get_model_metrics(self) -> dict[str, Any]:
        """Return latest measured validation metrics for the ML predictor & anomaly detector."""
        if not self._trained:
            self.fit()
        return dict(self._last_metrics)

    def predict(
        self,
        payload: dict[str, Any],
        *,
        duration_ms: float = 20.0,
        retry_count: int = 0,
    ) -> MLPredictionResult:
        """Compute ML failure probability, Isolation Forest anomaly score, and 0-100 risk score."""
        if not self._trained:
            self.fit()

        vec = self.extract_features(payload, duration_ms=duration_ms, retry_count=retry_count).reshape(1, -1)
        probs = self.classifier.predict_proba(vec)[0]
        fail_prob = float(probs[1]) if len(probs) > 1 else float(probs[0])

        # Isolation Forest decision_function: negative => anomaly, positive => inlier
        raw_df = float(self.iso_forest.decision_function(vec)[0])
        is_anomaly = bool(self.iso_forest.predict(vec)[0] == -1)
        # Map decision function roughly into [0, 1] where higher = more anomalous
        anomaly_score = round(float(np.clip(0.5 - raw_df * 1.6, 0.0, 1.0)), 3)

        # Combine classifier probability and anomaly score into a 0-100 risk score
        combined = min(1.0, 0.72 * fail_prob + 0.28 * anomaly_score)
        risk_score = round(combined * 100.0, 1)

        if risk_score >= 75.0:
            risk_level = "CRITICAL"
        elif risk_score >= 50.0:
            risk_level = "HIGH"
        elif risk_score >= 25.0:
            risk_level = "MEDIUM"
        else:
            risk_level = "LOW"

        factors: list[str] = []
        v = vec[0]
        if v[3] < 0.5:
            factors.append("Missing customer_email")
        if v[4] < 0.5:
            factors.append("Missing shipping_address")
        if v[5] < 0.5:
            factors.append("Unverified or suspended customer account")
        if v[2] >= 1.0:
            factors.append(f"Requested quantity exceeds available stock ratio ({v[2]:.2f}x)")
        if v[0] <= 0:
            factors.append(f"Invalid quantity ({v[0]})")
        if v[7] > 150.0:
            factors.append(f"Elevated workflow latency ({v[7]:.1f} ms)")
        if is_anomaly and not factors:
            factors.append("Statistical telemetry outlier flagged by Isolation Forest")
        if not factors:
            factors.append("Nominal telemetry within historical healthy distribution")

        return MLPredictionResult(
            risk_score=risk_score,
            failure_probability=round(fail_prob, 3),
            risk_level=risk_level,
            is_anomaly=is_anomaly,
            anomaly_score=anomaly_score,
            top_risk_factors=factors,
            model_source="SKLEARN_RANDOM_FOREST_AND_ISOLATION_FOREST",
        )
