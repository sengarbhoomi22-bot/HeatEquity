"""Spatially validated Machine Learning modeling for LST estimation / gap-filling.

Evaluates whether Sentinel-2 optical/SWIR spectral bands and spatial context
indices (3x3 neighborhood mean NDVI/NDBI/NDWI) can predict Landsat 9 Land Surface
Temperature (°C) without spatial data leakage, using 5-fold Spatial Block
Cross-Validation (2.5 km x 2.5 km blocks).
"""

from __future__ import annotations

import argparse
import json
from typing import Any

import joblib
import matplotlib
import numpy as np
import rasterio
from scipy.ndimage import uniform_filter
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, r2_score, root_mean_squared_error
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import XGBRegressor

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from pipeline.config import (
    FIGURES_DIR,
    MODELS_DIR,
    OUTPUTS_DIR,
    PROCESSED_DIR,
    TARGET_CRS,
)
from pipeline.preprocess import NODATA_F32

FEATURE_NAMES = [
    "B02_blue",
    "B03_green",
    "B04_red",
    "B08_nir",
    "B11_swir1",
    "S2_NDVI",
    "S2_NDBI",
    "S2_NDWI",
    "S2_NDVI_3x3",
    "S2_NDBI_3x3",
    "S2_NDWI_3x3",
]


def _local_mean_3x3(arr: np.ndarray, valid_mask: np.ndarray) -> np.ndarray:
    filled = np.where(valid_mask, arr, 0.0).astype(np.float64)
    counts = valid_mask.astype(np.float64)
    sum_3x3 = uniform_filter(filled, size=3, mode="nearest") * 9.0
    cnt_3x3 = uniform_filter(counts, size=3, mode="nearest") * 9.0
    with np.errstate(divide="ignore", invalid="ignore"):
        res = np.where(cnt_3x3 > 0, sum_3x3 / cnt_3x3, np.nan)
    return res.astype(np.float32)


def train_and_evaluate_ml(season_key: str = "summer_2026", max_train_samples: int = 80000) -> dict[str, Any]:
    """Train & spatially validate Ridge, RandomForest, and XGBoost on Pune pixels."""
    proc_dir = PROCESSED_DIR / season_key
    with rasterio.open(proc_dir / "lst_celsius.tif") as src:
        lst = src.read(1)
        transform = src.transform
        height, width = src.height, src.width

    with rasterio.open(proc_dir / "sentinel2_features_30m.tif") as src:
        s2_stack = src.read()  # (8, H, W): B02, B03, B04, B08, B11, NDVI, NDBI, NDWI

    with rasterio.open(proc_dir / "masks.tif") as src:
        pune_mask = src.read(1) == 1
        ls_valid = src.read(2) == 1
        s2_valid = src.read(3) == 1
        water_mask = src.read(4) == 1

    # Train/evaluate on valid non-water land pixels with both sensors valid
    valid_mask = (
        pune_mask
        & ls_valid
        & s2_valid
        & (~water_mask)
        & (lst != NODATA_F32)
        & np.all(s2_stack != NODATA_F32, axis=0)
    )

    ndvi_3x3 = _local_mean_3x3(s2_stack[5], valid_mask)
    ndbi_3x3 = _local_mean_3x3(s2_stack[6], valid_mask)
    ndwi_3x3 = _local_mean_3x3(s2_stack[7], valid_mask)

    feature_cube = np.vstack([s2_stack, ndvi_3x3[None, ...], ndbi_3x3[None, ...], ndwi_3x3[None, ...]])
    valid_mask &= np.all(np.isfinite(feature_cube), axis=0)

    rows, cols = np.where(valid_mask)
    X_all = feature_cube[:, rows, cols].T.astype(np.float32)
    y_all = lst[rows, cols].astype(np.float32)

    # Spatial blocks of ~2.5 km x 2.5 km (83 x 83 pixels at 30m) to avoid spatial autocorrelation leakage
    block_size_px = 83
    block_ids_all = (rows // block_size_px) * 1000 + (cols // block_size_px)

    rng = np.random.default_rng(42)
    if len(y_all) > max_train_samples:
        idx = rng.choice(len(y_all), size=max_train_samples, replace=False)
        X = X_all[idx]
        y = y_all[idx]
        groups = block_ids_all[idx]
    else:
        X, y, groups = X_all, y_all, block_ids_all

    n_blocks = int(np.unique(groups).size)
    n_splits = min(5, n_blocks)
    gkf = GroupKFold(n_splits=n_splits)

    candidates = {
        "ridge_baseline": lambda: Pipeline(
            [("scaler", StandardScaler()), ("model", Ridge(alpha=1.0))]
        ),
        "random_forest": lambda: RandomForestRegressor(
            n_estimators=120,
            max_depth=14,
            min_samples_leaf=15,
            n_jobs=-1,
            random_state=42,
        ),
        "xgboost": lambda: XGBRegressor(
            n_estimators=250,
            max_depth=6,
            learning_rate=0.06,
            subsample=0.8,
            colsample_bytree=0.8,
            reg_lambda=2.0,
            n_jobs=-1,
            random_state=42,
            tree_method="hist",
        ),
    }

    model_results: dict[str, Any] = {}
    oof_preds_by_model: dict[str, np.ndarray] = {}

    for name, builder in candidates.items():
        oof_pred = np.zeros_like(y, dtype=np.float32)
        fold_metrics = []
        for fold_idx, (tr_idx, te_idx) in enumerate(gkf.split(X, y, groups), start=1):
            est = builder()
            est.fit(X[tr_idx], y[tr_idx])
            pred = est.predict(X[te_idx]).astype(np.float32)
            oof_pred[te_idx] = pred
            fold_metrics.append(
                {
                    "fold": fold_idx,
                    "n_test": int(len(te_idx)),
                    "mae_c": round(float(mean_absolute_error(y[te_idx], pred)), 3),
                    "rmse_c": round(float(root_mean_squared_error(y[te_idx], pred)), 3),
                    "r2": round(float(r2_score(y[te_idx], pred)), 4),
                }
            )
        oof_preds_by_model[name] = oof_pred
        model_results[name] = {
            "spatial_cv_mae_c": round(float(mean_absolute_error(y, oof_pred)), 3),
            "spatial_cv_rmse_c": round(float(root_mean_squared_error(y, oof_pred)), 3),
            "spatial_cv_r2": round(float(r2_score(y, oof_pred)), 4),
            "folds": fold_metrics,
        }

    best_name = min(model_results, key=lambda k: model_results[k]["spatial_cv_rmse_c"])
    best_est = candidates[best_name]()
    best_est.fit(X, y)

    # Extract feature importances if supported
    if hasattr(best_est, "feature_importances_"):
        raw_imp = best_est.feature_importances_
    elif isinstance(best_est, Pipeline) and hasattr(best_est.named_steps["model"], "coef_"):
        raw_imp = np.abs(best_est.named_steps["model"].coef_)
    else:
        raw_imp = np.zeros(len(FEATURE_NAMES))
    norm_imp = raw_imp / max(float(np.sum(raw_imp)), 1e-9)
    feature_importance = sorted(
        [
            {"feature": fname, "importance": round(float(imp), 4)}
            for fname, imp in zip(FEATURE_NAMES, norm_imp)
        ],
        key=lambda d: d["importance"],
        reverse=True,
    )

    # Predict across ALL valid Pune land pixels to compare against satellite LST
    pred_full = best_est.predict(X_all).astype(np.float32)
    pred_map = np.full((height, width), NODATA_F32, dtype=np.float32)
    resid_map = np.full((height, width), NODATA_F32, dtype=np.float32)
    pred_map[rows, cols] = pred_full
    resid_map[rows, cols] = pred_full - y_all

    with rasterio.open(
        proc_dir / "ml_predicted_lst_c.tif",
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=2,
        dtype="float32",
        crs=TARGET_CRS,
        transform=transform,
        nodata=NODATA_F32,
        compress="deflate",
    ) as dst:
        dst.write(pred_map, 1)
        dst.set_band_description(1, "ML_Predicted_LST_C")
        dst.write(resid_map, 2)
        dst.set_band_description(2, "Residual_Pred_Minus_Obs_C")

    # Save trained model artifact
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    model_path = MODELS_DIR / f"lst_spatial_model_{season_key}.joblib"
    joblib.dump(
        {
            "model": best_est,
            "model_name": best_name,
            "feature_names": FEATURE_NAMES,
            "season_key": season_key,
            "target": "Landsat_9_C2L2_LST_C",
        },
        model_path,
    )

    # Diagnostic scatter plot: Observed vs Spatial-CV Predicted LST
    fig_dir = FIGURES_DIR / season_key
    fig_dir.mkdir(parents=True, exist_ok=True)
    best_oof = oof_preds_by_model[best_name]
    fig, ax = plt.subplots(figsize=(6.2, 5.5), dpi=160)
    hb = ax.hexbin(y, best_oof, gridsize=55, cmap="viridis", mincnt=3)
    lims = [float(min(y.min(), best_oof.min())), float(max(y.max(), best_oof.max()))]
    ax.plot(lims, lims, "r--", linewidth=1.3, label="1:1 Ideal Fit")
    m_res = model_results[best_name]
    ax.set_title(
        f"Spatial Block CV ({best_name}):\n"
        f"MAE={m_res['spatial_cv_mae_c']:.2f}°C, RMSE={m_res['spatial_cv_rmse_c']:.2f}°C, R²={m_res['spatial_cv_r2']:.3f}"
    )
    ax.set_xlabel("Observed Landsat 9 LST (°C)")
    ax.set_ylabel("Spatial-CV Predicted LST (°C)")
    ax.legend(loc="upper left")
    ax.grid(linestyle=":", alpha=0.4)
    fig.colorbar(hb, ax=ax, label="Sample density")
    fig_path = fig_dir / "ml_spatial_cv_parity.png"
    fig.tight_layout()
    fig.savefig(fig_path)
    plt.close(fig)

    metrics_payload = {
        "season_key": season_key,
        "task": "Cross-sensor spatial LST estimation & gap-filling from Sentinel-2 surface reflectance",
        "target": "Landsat 9 C2 L2 Land Surface Temperature (°C)",
        "validation_strategy": f"{n_splits}-fold Spatial Block GroupKFold ({block_size_px * 30 / 1000:.2f} km blocks, zero spatial coordinate leakage)",
        "total_valid_land_pixels": int(len(y_all)),
        "sample_size_used": int(len(y)),
        "spatial_blocks_count": n_blocks,
        "best_model": best_name,
        "model_comparison": model_results,
        "full_pune_comparison": {
            "mae_c": round(float(mean_absolute_error(y_all, pred_full)), 3),
            "rmse_c": round(float(root_mean_squared_error(y_all, pred_full)), 3),
            "r2": round(float(r2_score(y_all, pred_full)), 4),
            "mean_bias_c": round(float(np.mean(pred_full - y_all)), 3),
        },
        "feature_importance": feature_importance,
        "model_artifact_path": str(model_path),
        "parity_figure_path": str(fig_path),
        "limitations": [
            "Optical and SWIR reflectance (Sentinel-2) captures vegetation cover, moisture, and imperviousness but cannot directly measure material thermal inertia, roof emissivity variations, anthropogenic waste heat, or 3D building canyon shading.",
            "Trained on a single daytime summer snapshot (~10:57 AM IST) and cannot generalize to nighttime temperatures or other seasons without retraining.",
            "Spatial block cross-validation prevents spatial memorization; residual RMSE reflects true physical variance unexplained by passive optical indices alone.",
        ],
    }

    out_path = OUTPUTS_DIR / f"ml_metrics_{season_key}.json"
    out_path.write_text(json.dumps(metrics_payload, indent=2), encoding="utf-8")
    return metrics_payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Train & spatially validate LST ML model.")
    parser.add_argument("--season", default="summer_2026")
    args = parser.parse_args()
    res = train_and_evaluate_ml(args.season)
    best = res["best_model"]
    print(f"Best ML model ({args.season}): {best}")
    print("  Spatial CV:", res["model_comparison"][best])


if __name__ == "__main__":
    main()
