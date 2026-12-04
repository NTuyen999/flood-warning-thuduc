"""Train and compare per-segment flood risk models (RandomForest vs XGBoost).

Data provenance & transparency:
- Terrain features: real Copernicus DEM GLO-90 elevations fetched from
  Open-Meteo Elevation API (`data/processed/segment_elevation.csv`).
- Historical weather: real Open-Meteo archive hourly data (`data/processed/weather_clean.csv`).
- Flood susceptibility tiers: weak-supervision labels constructed from
  published TP Thu Duc flood hotspot lists (Kha Van Can, To Ngoc Van, Quoc Lo 13,
  Do Xuan Hop, Nguyen Duy Trinh, Luong Dinh Cua, Nguyen Thi Dinh, Tran Nao,
  Vo Van Ngan, Dang Van Bi, Le Van Viet...) combined with DEM low-lying/slope
  profile and rainfall intensity. Not real municipal water-level sensor telemetry.
"""

from __future__ import annotations

import json
from pathlib import Path

import joblib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.metrics import (
    auc,
    average_precision_score,
    brier_score_loss,
    f1_score,
    mean_absolute_error,
    precision_recall_curve,
    r2_score,
    roc_auc_score,
    roc_curve,
)

ROOT = Path(__file__).resolve().parents[3]
ELEV_CSV = ROOT / "data" / "processed" / "segment_elevation.csv"
WEATHER_CSV = ROOT / "data" / "processed" / "weather_clean.csv"
MODEL_OUT = ROOT / "ml" / "saved_models" / "segment_risk_model.joblib"
METRICS_CSV = ROOT / "ml" / "outputs" / "metrics" / "segment_risk_model_comparison.csv"
SEG_SUMMARY_CSV = ROOT / "ml" / "outputs" / "metrics" / "segment_terrain_risk_summary.csv"
FIG_IMPORTANCE = ROOT / "ml" / "outputs" / "figures" / "segment_risk_feature_importance.png"
FIG_ROC_PR = ROOT / "ml" / "outputs" / "figures" / "segment_risk_roc_pr.png"

FEATURE_COLS = [
    "elev_min_m",
    "elev_mean_m",
    "elev_std_m",
    "elev_range_m",
    "slope_pct",
    "low_lying_score",
    "known_hotspot_tier",
    "rain_1h",
    "rain_3h",
    "rain_6h",
    "rain_24h",
    "relative_humidity_2m",
    "pressure_msl",
    "rainy_season",
]

# Documented TP Thu Duc flood hotspot reference priors (road_name -> tier):
# Tier 2: Chronic deep-flooding corridors reported by municipal authorities/press
#         (Kha Van Can, To Ngoc Van, Quoc Lo 13, Do Xuan Hop, Nguyen Duy Trinh,
#          Luong Dinh Cua, Nguyen Thi Dinh, Tran Nao).
# Tier 1: Moderate/localized drainage bottlenecks during heavy downpours
#         (Vo Van Ngan, Dang Van Bi, Le Van Viet, Le Van Chi, Hoang Dieu 2).
# Tier 0: Other arterial roads in the 29-segment network.
FLOOD_HOTSPOT_TIERS: dict[str, int] = {
    "Kha Vạn Cân": 2,
    "Tô Ngọc Vân": 2,
    "Quốc lộ 13": 2,
    "Đỗ Xuân Hợp": 2,
    "Nguyễn Duy Trinh": 2,
    "Lương Định Của": 2,
    "Nguyễn Thị Định": 2,
    "Trần Não": 2,
    "Võ Văn Ngân": 1,
    "Đặng Văn Bi": 1,
    "Lê Văn Việt": 1,
    "Lê Văn Chí": 1,
    "Hoàng Diệu 2": 1,
    "Phạm Văn Đồng": 0,
    "Xa lộ Hà Nội": 0,
    "Man Thiện": 0,
}


def build_weather_regimes(sample_seed: int = 42) -> pd.DataFrame:
    """Extract leakage-free hourly weather features and stratified regimes from weather_clean.csv."""
    df = pd.read_csv(WEATHER_CSV)
    df["rain_1h"] = df["rain"].fillna(df["precipitation"]).clip(lower=0.0)
    df["rain_3h"] = df["rain_1h"].rolling(3, min_periods=1).sum()
    df["rain_6h"] = df["rain_1h"].rolling(6, min_periods=1).sum()
    df["rain_24h"] = df["rain_1h"].rolling(24, min_periods=1).sum()
    df = df.dropna(subset=["relative_humidity_2m", "pressure_msl", "year", "rainy_season"]).copy()

    # Keep all notable rain hours (rain_3h >= 3.0 mm) + balanced light/dry hours per split
    heavy_or_mod = df[df["rain_3h"] >= 3.0]
    light_rain = df[(df["rain_3h"] > 0.0) & (df["rain_3h"] < 3.0)].sample(
        n=min(1500, int((df["rain_3h"] < 3.0).sum())), random_state=sample_seed
    )
    dry_hours = df[df["rain_3h"] == 0.0].sample(
        n=min(1500, int((df["rain_3h"] == 0.0).sum())), random_state=sample_seed + 1
    )
    sampled = (
        pd.concat([heavy_or_mod, light_rain, dry_hours], ignore_index=True)
        .drop_duplicates(subset=["time"])
        .sort_values("time")
        .reset_index(drop=True)
    )
    return sampled


def compute_reference_susceptibility(frame: pd.DataFrame, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """Transparent weak-supervision flood susceptibility formula (0..1 prob and binary label)."""
    rain_term = (
        0.028 * np.minimum(frame["rain_1h"].to_numpy(), 50.0)
        + 0.022 * np.minimum(frame["rain_3h"].to_numpy(), 80.0)
        + 0.010 * np.minimum(frame["rain_6h"].to_numpy(), 100.0)
        + 0.003 * np.minimum(frame["rain_24h"].to_numpy(), 150.0)
    )
    terrain_term = (
        2.3 * (frame["low_lying_score"].to_numpy() - 0.30)
        + 0.60 * np.maximum(0.0, 0.85 - frame["slope_pct"].to_numpy())
    )
    hotspot_term = 0.72 * frame["known_hotspot_tier"].to_numpy()
    met_term = (
        0.22 * frame["rainy_season"].to_numpy()
        + 0.010 * (frame["relative_humidity_2m"].to_numpy() - 75.0)
    )
    interaction = 0.026 * frame["rain_3h"].to_numpy() * (
        0.35 + frame["low_lying_score"].to_numpy() + 0.22 * frame["known_hotspot_tier"].to_numpy()
    )

    logit = -3.65 + rain_term + terrain_term + hotspot_term + met_term + interaction
    # Realistic drainage/local uncertainty noise
    noisy_logit = logit + rng.normal(0.0, 0.35, size=len(frame))
    ref_prob = 1.0 / (1.0 + np.exp(-np.clip(logit, -15, 15)))
    sample_prob = 1.0 / (1.0 + np.exp(-np.clip(noisy_logit, -15, 15)))
    binary_label = (sample_prob >= 0.50).astype(int)
    return ref_prob, binary_label


def build_training_table(seed: int = 42) -> pd.DataFrame:
    elev = pd.read_csv(ELEV_CSV)
    elev["known_hotspot_tier"] = elev["road_name"].map(lambda r: FLOOD_HOTSPOT_TIERS.get(r, 0))
    weather = build_weather_regimes(seed)

    # Cross-join segments with sampled hourly regimes
    elev["_key"] = 1
    weather_cols = [
        "time", "year", "rain_1h", "rain_3h", "rain_6h", "rain_24h",
        "relative_humidity_2m", "pressure_msl", "rainy_season",
    ]
    w_sub = weather[weather_cols].copy()
    w_sub["_key"] = 1
    df = elev.merge(w_sub, on="_key").drop(columns=["_key"])

    rng = np.random.default_rng(seed)
    ref_prob, y = compute_reference_susceptibility(df, rng)
    df["ref_prob"] = ref_prob
    df["ref_score_0_100"] = np.round(ref_prob * 100.0, 2)
    df["high_risk_label"] = y
    return df


def _evaluate(name: str, probs: np.ndarray, y_true: np.ndarray, pred_scores: np.ndarray, ref_scores: np.ndarray) -> dict:
    preds = (probs >= 0.5).astype(int)
    roc = roc_auc_score(y_true, probs)
    pr = average_precision_score(y_true, probs)
    f1 = f1_score(y_true, preds)
    brier = brier_score_loss(y_true, probs)
    mae = mean_absolute_error(ref_scores, pred_scores)
    rmse = float(np.sqrt(np.mean((ref_scores - pred_scores) ** 2)))
    r2 = r2_score(ref_scores, pred_scores)
    return {
        "model": name,
        "roc_auc": round(float(roc), 4),
        "pr_auc": round(float(pr), 4),
        "f1_score": round(float(f1), 4),
        "brier_score": round(float(brier), 4),
        "mae_score_0_100": round(float(mae), 2),
        "rmse_score_0_100": round(rmse, 2),
        "r2_score_0_100": round(float(r2), 4),
    }


def _save_plots(
    y_test: np.ndarray,
    rf_probs: np.ndarray,
    xgb_probs: np.ndarray,
    xgb_model: xgb.XGBClassifier,
    x_test: pd.DataFrame,
) -> None:
    FIG_IMPORTANCE.parent.mkdir(parents=True, exist_ok=True)

    # 1. Plot XGBoost TreeSHAP mean(|SHAP|) vs impurity feature importance
    dmat = xgb.DMatrix(x_test[FEATURE_COLS], feature_names=FEATURE_COLS)
    contribs = xgb_model.get_booster().predict(dmat, pred_contribs=True)[:, :-1]
    mean_abs_shap = np.mean(np.abs(contribs), axis=0)
    imp_df = (
        pd.DataFrame({"feature": FEATURE_COLS, "mean_abs_shap": mean_abs_shap})
        .sort_values("mean_abs_shap", ascending=True)
    )

    fig, ax = plt.subplots(figsize=(8.5, 5.2))
    ax.barh(imp_df["feature"], imp_df["mean_abs_shap"], color="#0B6BCB")
    ax.set_xlabel("Mean |TreeSHAP value| (impact on log-odds)")
    ax.set_title("Segment Flood Risk Model - Feature Importance (XGBoost TreeSHAP)")
    ax.grid(axis="x", alpha=0.25)
    fig.tight_layout()
    fig.savefig(FIG_IMPORTANCE, dpi=150)
    plt.close(fig)

    # 2. Plot ROC & PR comparison curves
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.6))
    for label, probs, color in [
        ("RandomForest", rf_probs, "#2E9E5B"),
        ("XGBoost", xgb_probs, "#0B6BCB"),
    ]:
        fpr, tpr, _ = roc_curve(y_test, probs)
        ax1.plot(fpr, tpr, label=f"{label} (AUC={auc(fpr, tpr):.3f})", color=color, lw=2)
        prec, rec, _ = precision_recall_curve(y_test, probs)
        ap = average_precision_score(y_test, probs)
        ax2.plot(rec, prec, label=f"{label} (PR-AUC={ap:.3f})", color=color, lw=2)

    ax1.plot([0, 1], [0, 1], "k--", alpha=0.4)
    ax1.set_title("ROC Curve (Test 2025-2026)")
    ax1.set_xlabel("False Positive Rate")
    ax1.set_ylabel("True Positive Rate")
    ax1.legend(loc="lower right")
    ax1.grid(alpha=0.25)

    ax2.set_title("Precision-Recall Curve (Test 2025-2026)")
    ax2.set_xlabel("Recall")
    ax2.set_ylabel("Precision")
    ax2.legend(loc="lower left")
    ax2.grid(alpha=0.25)

    fig.tight_layout()
    fig.savefig(FIG_ROC_PR, dpi=150)
    plt.close(fig)


def train_and_evaluate() -> dict:
    df = build_training_table()
    train_df = df[df["year"] <= 2023]
    val_df = df[df["year"] == 2024]
    test_df = df[df["year"] >= 2025]

    x_train, y_train = train_df[FEATURE_COLS], train_df["high_risk_label"].to_numpy()
    x_val, y_val = val_df[FEATURE_COLS], val_df["high_risk_label"].to_numpy()
    x_test, y_test = test_df[FEATURE_COLS], test_df["high_risk_label"].to_numpy()
    s_train = train_df["ref_score_0_100"].to_numpy()
    s_val = val_df["ref_score_0_100"].to_numpy()
    s_test = test_df["ref_score_0_100"].to_numpy()

    rf = RandomForestClassifier(
        n_estimators=180,
        max_depth=12,
        min_samples_leaf=5,
        class_weight="balanced",
        random_state=42,
        n_jobs=-1,
    )
    rf.fit(x_train, y_train)
    rf_reg = RandomForestRegressor(
        n_estimators=140,
        max_depth=12,
        min_samples_leaf=5,
        random_state=42,
        n_jobs=-1,
    )
    rf_reg.fit(x_train, s_train)

    xgb_clf = xgb.XGBClassifier(
        n_estimators=220,
        max_depth=5,
        learning_rate=0.06,
        subsample=0.85,
        colsample_bytree=0.85,
        eval_metric="logloss",
        random_state=42,
        n_jobs=-1,
    )
    xgb_clf.fit(x_train, y_train, eval_set=[(x_val, y_val)], verbose=False)
    xgb_reg = xgb.XGBRegressor(
        n_estimators=220,
        max_depth=5,
        learning_rate=0.06,
        subsample=0.85,
        colsample_bytree=0.85,
        eval_metric="rmse",
        random_state=42,
        n_jobs=-1,
    )
    xgb_reg.fit(x_train, s_train, eval_set=[(x_val, s_val)], verbose=False)

    rf_val_scores = np.clip(rf_reg.predict(x_val), 0.0, 100.0)
    xgb_val_scores = np.clip(xgb_reg.predict(x_val), 0.0, 100.0)
    rf_test_probs = rf.predict_proba(x_test)[:, 1]
    xgb_test_probs = xgb_clf.predict_proba(x_test)[:, 1]
    rf_test_scores = np.clip(rf_reg.predict(x_test), 0.0, 100.0)
    xgb_test_scores = np.clip(xgb_reg.predict(x_test), 0.0, 100.0)

    metrics = [
        {
            "split": "val_2024",
            **_evaluate("RandomForest", rf.predict_proba(x_val)[:, 1], y_val, rf_val_scores, s_val),
        },
        {
            "split": "val_2024",
            **_evaluate("XGBoost", xgb_clf.predict_proba(x_val)[:, 1], y_val, xgb_val_scores, s_val),
        },
        {
            "split": "test_2025_2026",
            **_evaluate("RandomForest", rf_test_probs, y_test, rf_test_scores, s_test),
        },
        {
            "split": "test_2025_2026",
            **_evaluate("XGBoost", xgb_test_probs, y_test, xgb_test_scores, s_test),
        },
    ]

    METRICS_CSV.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(metrics).to_csv(METRICS_CSV, index=False, encoding="utf-8")

    # Select winner on validation PR-AUC
    val_rf = metrics[0]["pr_auc"]
    val_xgb = metrics[1]["pr_auc"]
    if val_xgb >= val_rf:
        winner_name, winner_model, winner_reg = "XGBoost", xgb_clf, xgb_reg
    else:
        winner_name, winner_model, winner_reg = "RandomForest", rf, rf_reg

    # Generate 29-segment benchmark table under standard rain stress scenarios (0 / 15 / 35 mm/3h)
    elev = pd.read_csv(ELEV_CSV)
    elev["known_hotspot_tier"] = elev["road_name"].map(lambda r: FLOOD_HOTSPOT_TIERS.get(r, 0))
    summary_rows = []
    for _, row in elev.iterrows():
        entry = {
            "segment_id": row["segment_id"],
            "name": row["name"],
            "elev_min_m": row["elev_min_m"],
            "elev_mean_m": row["elev_mean_m"],
            "slope_pct": row["slope_pct"],
            "known_hotspot_tier": int(row["known_hotspot_tier"]),
        }
        for label, r1, r3, r6, r24, hum, season in [
            ("score_dry", 0.0, 0.0, 0.0, 2.0, 72.0, 0),
            ("score_moderate_15mm", 6.0, 15.0, 22.0, 30.0, 88.0, 1),
            ("score_heavy_35mm", 18.0, 35.0, 52.0, 75.0, 94.0, 1),
        ]:
            feat = pd.DataFrame([{
                **{c: row[c] for c in FEATURE_COLS[:7]},
                "rain_1h": r1,
                "rain_3h": r3,
                "rain_6h": r6,
                "rain_24h": r24,
                "relative_humidity_2m": hum,
                "pressure_msl": 1008.0,
                "rainy_season": season,
            }])[FEATURE_COLS]
            entry[label] = round(float(np.clip(winner_reg.predict(feat)[0], 0.0, 100.0)), 1)
        summary_rows.append(entry)

    pd.DataFrame(summary_rows).sort_values("score_heavy_35mm", ascending=False).to_csv(
        SEG_SUMMARY_CSV, index=False, encoding="utf-8"
    )

    _save_plots(y_test, rf_test_probs, xgb_test_probs, xgb_clf, x_test)

    bundle = {
        "model_name": winner_name,
        "model": winner_model,
        "score_regressor": winner_reg,
        "feature_cols": FEATURE_COLS,
        "hotspot_tiers": FLOOD_HOTSPOT_TIERS,
        "dataset_rows": int(len(df)),
        "train_rows": int(len(train_df)),
        "val_rows": int(len(val_df)),
        "test_rows": int(len(test_df)),
        "positive_rate": round(float(df["high_risk_label"].mean()), 4),
        "metrics": metrics,
        "provenance_note": (
            "Combines Open-Meteo Copernicus DEM elevations + Open-Meteo historical hourly weather "
            "+ municipal Thu Duc flood-hotspot corridor priors."
        ),
    }
    MODEL_OUT.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, MODEL_OUT)
    return {"winner": winner_name, "metrics": metrics, "rows": len(df)}


if __name__ == "__main__":
    out = train_and_evaluate()
    print(f"Trained on {out['rows']} segment-hour samples. Winner: {out['winner']}")
    for m in out["metrics"]:
        print(
            f"  [{m['split']}] {m['model']}: ROC-AUC={m['roc_auc']}, PR-AUC={m['pr_auc']}, "
            f"F1={m['f1_score']}, MAE={m['mae_score_0_100']}, RMSE={m['rmse_score_0_100']}"
        )
    print(f"Saved model bundle -> {MODEL_OUT}")
    print(f"Saved metrics -> {METRICS_CSV}")
    print(f"Saved plots -> {FIG_IMPORTANCE}, {FIG_ROC_PR}")
