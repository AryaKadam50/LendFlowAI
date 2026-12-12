"""Synthetic demonstration scikit-learn risk & anomaly scorer (NOT real-world validated)."""
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

import numpy as np
from sklearn.ensemble import IsolationForest
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from backend.models.financial import RiskFeatureSet
from backend.models.underwriting import DemoMLRiskPrediction

FEATURE_NAMES: List[str] = [
    "dti_ratio",
    "expense_burden_ratio",
    "cash_buffer_months",
    "income_consistency_score",
    "income_stability_score",
    "discrepancy_flag_count",
]


def _generate_synthetic_training_data(seed: int = 42, n_samples: int = 250) -> Tuple[np.ndarray, np.ndarray]:
    """Generate a reproducible synthetic dataset solely for demonstration model fitting."""
    rng = np.random.default_rng(seed)
    n_healthy = int(n_samples * 0.6)
    n_risky = n_samples - n_healthy

    healthy = np.column_stack(
        [
            np.clip(rng.normal(0.14, 0.10, size=n_healthy), 0.0, 0.34),
            np.clip(rng.normal(0.55, 0.12, size=n_healthy), 0.25, 0.80),
            np.clip(rng.normal(4.0, 1.5, size=n_healthy), 1.2, 8.0),
            np.clip(rng.normal(0.96, 0.04, size=n_healthy), 0.85, 1.0),
            np.clip(rng.normal(0.84, 0.06, size=n_healthy), 0.70, 1.0),
            np.zeros(n_healthy, dtype=float),
        ]
    )
    risky = np.column_stack(
        [
            np.clip(rng.normal(0.48, 0.12, size=n_risky), 0.25, 0.75),
            np.clip(rng.normal(0.95, 0.15, size=n_risky), 0.65, 1.30),
            np.clip(rng.normal(0.9, 0.7, size=n_risky), 0.0, 3.0),
            np.clip(rng.normal(0.65, 0.18, size=n_risky), 0.25, 1.0),
            np.clip(rng.normal(0.55, 0.15, size=n_risky), 0.25, 0.90),
            rng.integers(0, 4, size=n_risky).astype(float),
        ]
    )

    X = np.vstack([healthy, risky])
    y = np.concatenate([np.zeros(n_healthy, dtype=int), np.ones(n_risky, dtype=int)])
    perm = rng.permutation(len(y))
    return X[perm], y[perm]


@lru_cache(maxsize=1)
def _get_demo_models() -> Tuple[Pipeline, IsolationForest, SimpleImputer]:
    """Train and cache lightweight synthetic demonstration models (fit time < 20ms)."""
    X_train, y_train = _generate_synthetic_training_data(seed=42, n_samples=250)
    imputer = SimpleImputer(strategy="median")
    X_imp = imputer.fit_transform(X_train)

    clf_pipeline = Pipeline(
        [
            ("scaler", StandardScaler()),
            ("logreg", LogisticRegression(solver="lbfgs", random_state=42, max_iter=500)),
        ]
    )
    clf_pipeline.fit(X_imp, y_train)

    # Fit IsolationForest on the normal synthetic baseline so clean profiles are inliers
    normal_rows = X_imp[y_train == 0]
    anomaly_model = IsolationForest(
        n_estimators=75,
        contamination=0.05,
        random_state=42,
    )
    anomaly_model.fit(normal_rows)
    return clf_pipeline, anomaly_model, imputer


def score_risk_features_demo(features: RiskFeatureSet) -> Optional[DemoMLRiskPrediction]:
    """Run synthetic demonstration LogisticRegression & IsolationForest scoring on RiskFeatureSet."""
    # Require at least core income or ratio evidence so we don't hallucinate predictions on empty packets
    if (
        features.monthly_net_income is None
        and features.dti_ratio is None
        and features.expense_burden_ratio is None
    ):
        return None

    clf_pipeline, anomaly_model, imputer = _get_demo_models()

    raw_row = np.array(
        [
            [
                np.nan if features.dti_ratio is None else float(features.dti_ratio),
                np.nan if features.expense_burden_ratio is None else float(features.expense_burden_ratio),
                np.nan if features.cash_buffer_months is None else float(features.cash_buffer_months),
                np.nan
                if features.income_consistency_score is None
                else float(features.income_consistency_score),
                np.nan
                if features.income_stability_score is None
                else float(features.income_stability_score),
                float(features.discrepancy_flag_count),
            ]
        ],
        dtype=float,
    )
    row_imp = imputer.transform(raw_row)
    prob = float(clf_pipeline.predict_proba(row_imp)[0, 1])

    scaler: StandardScaler = clf_pipeline.named_steps["scaler"]
    logreg: LogisticRegression = clf_pipeline.named_steps["logreg"]
    z_vals = scaler.transform(row_imp)[0]
    contribs: Dict[str, float] = {
        name: round(float(logreg.coef_[0][idx] * z_vals[idx]), 4)
        for idx, name in enumerate(FEATURE_NAMES)
    }

    anomaly_pred = int(anomaly_model.predict(row_imp)[0])
    anomaly_score = round(float(anomaly_model.decision_function(row_imp)[0]), 4)

    return DemoMLRiskPrediction(
        is_demonstration_model=True,
        model_name="synthetic_demo_logreg_and_isoforest_v1",
        estimated_risk_probability=round(prob, 4),
        anomaly_detected=(anomaly_pred == -1),
        anomaly_score=anomaly_score,
        feature_contributions=contribs,
    )
