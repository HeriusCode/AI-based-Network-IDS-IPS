"""Train the deployable BENIGN/ATTACK detector across CIC2017/2018 and Mininet.

Unlike the lab-only trainer, this pipeline samples every capture source and both
labels independently.  Threshold calibration constrains the worst per-domain
false-positive rate so benign CIC flows are not forwarded to the attack-family
classifier as fabricated attacks.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.metrics import confusion_matrix, f1_score, precision_score, recall_score, roc_auc_score
from sklearn.pipeline import Pipeline

try:
    from src.common import parquet_source_files, read_sampled_dataframe, save_json
    from src.train_mininet_lab import load_lab_flows, session_split
except ModuleNotFoundError:
    from common import parquet_source_files, read_sampled_dataframe, save_json
    from train_mininet_lab import load_lab_flows, session_split


ROOT = Path(__file__).resolve().parents[1]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cic2017", type=Path, default=Path("data/processed/cicids2017_with_meta.parquet"))
    parser.add_argument("--cic2018", type=Path, default=Path("data/processed/cse_cic_ids2018_clean.parquet"))
    parser.add_argument("--lab", type=Path, default=Path("data/mininet/lab_flows.jsonl"))
    parser.add_argument("--model", type=Path, default=Path("models/detection_model_candidate.joblib"))
    parser.add_argument("--metrics", type=Path, default=Path("results/operational_detection_metrics.json"))
    parser.add_argument("--rows-per-source-label", type=int, default=5_000)
    parser.add_argument("--trees", type=int, default=300)
    parser.add_argument("--max-domain-fpr", type=float, default=0.02)
    parser.add_argument("--random-state", type=int, default=42)
    return parser.parse_args()


def load_cic_samples(path: Path, domain: str, limit: int, seed: int) -> pd.DataFrame:
    sources = sorted(parquet_source_files(path))
    parts: list[pd.DataFrame] = []
    for source_index, source in enumerate(sources):
        for target in (0, 1):
            try:
                frame = read_sampled_dataframe(
                    path, limit, seed + source_index * 11 + target,
                    filter_values={"source_file": [source], "target": [target]},
                )
            except ValueError:
                continue
            if frame.empty:
                continue
            frame["domain"] = domain
            frame["capture_source"] = source
            parts.append(frame)
            print(f"{domain}/{source}/target={target}: {len(frame):,}", flush=True)
    if not parts:
        raise ValueError(f"Không lấy được mẫu từ {path}")
    return pd.concat(parts, ignore_index=True)


def split_cic(frame: pd.DataFrame, seed: int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    train_parts: list[pd.DataFrame] = []
    validation_parts: list[pd.DataFrame] = []
    test_parts: list[pd.DataFrame] = []
    for index, (_key, part) in enumerate(frame.groupby(["domain", "capture_source", "target"], sort=True)):
        shuffled = part.sample(frac=1.0, random_state=seed + index).reset_index(drop=True)
        validation_count = max(1, round(len(shuffled) * 0.20))
        test_count = max(1, round(len(shuffled) * 0.20))
        train_parts.append(shuffled.iloc[: len(shuffled) - validation_count - test_count])
        validation_parts.append(shuffled.iloc[len(shuffled) - validation_count - test_count : -test_count])
        test_parts.append(shuffled.iloc[-test_count:])
    return tuple(pd.concat(parts, ignore_index=True) for parts in (train_parts, validation_parts, test_parts))


def balanced_domain_label_weights(frame: pd.DataFrame) -> np.ndarray:
    counts = frame.groupby(["domain", "target"]).size().to_dict()
    weights = np.array([1.0 / counts[(domain, target)] for domain, target in zip(frame["domain"], frame["target"], strict=True)])
    return weights / weights.mean()


def make_model(trees: int, seed: int) -> Pipeline:
    return Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("classifier", RandomForestClassifier(
            n_estimators=trees,
            min_samples_leaf=1,
            max_features="sqrt",
            class_weight=None,
            random_state=seed,
            n_jobs=-1,
        )),
    ])


def score_rows(frame: pd.DataFrame, scores: np.ndarray, threshold: float) -> dict[str, Any]:
    truth = frame["target"].to_numpy(int)
    predicted = (scores >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(truth, predicted, labels=[0, 1]).ravel()
    return {
        "rows": int(len(frame)),
        "threshold": float(threshold),
        "tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp),
        "fpr": float(fp / max(1, fp + tn)),
        "precision": float(precision_score(truth, predicted, zero_division=0)),
        "recall": float(recall_score(truth, predicted, zero_division=0)),
        "f1": float(f1_score(truth, predicted, zero_division=0)),
        "roc_auc": float(roc_auc_score(truth, scores)) if len(np.unique(truth)) == 2 else None,
    }


def choose_threshold(frame: pd.DataFrame, scores: np.ndarray, max_domain_fpr: float) -> tuple[float, dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for threshold in np.linspace(0.05, 0.95, 181):
        overall = score_rows(frame, scores, float(threshold))
        domains = {
            str(domain): score_rows(part, scores[part.index.to_numpy()], float(threshold))
            for domain, part in frame.groupby("domain", sort=True)
        }
        worst_fpr = max(item["fpr"] for item in domains.values())
        candidates.append({"threshold": float(threshold), "overall": overall, "domains": domains, "worst_fpr": worst_fpr})
    feasible = [item for item in candidates if item["worst_fpr"] <= max_domain_fpr]
    if feasible:
        best = max(feasible, key=lambda item: (item["overall"]["f1"], item["overall"]["recall"], -item["worst_fpr"]))
    else:
        best = min(candidates, key=lambda item: (item["worst_fpr"], -item["overall"]["f1"]))
    return float(best["threshold"]), best


def grouped_metrics(frame: pd.DataFrame, scores: np.ndarray, threshold: float) -> dict[str, Any]:
    result: dict[str, Any] = {"overall": score_rows(frame, scores, threshold), "domains": {}, "sources": {}}
    for domain, part in frame.groupby("domain", sort=True):
        result["domains"][str(domain)] = score_rows(part, scores[part.index.to_numpy()], threshold)
    for source, part in frame.groupby("capture_source", sort=True):
        result["sources"][str(source)] = score_rows(part, scores[part.index.to_numpy()], threshold)
    return result


def main() -> None:
    args = parse_args()
    lab, features = load_lab_flows(args.lab)
    lab_split = session_split(lab)
    lab = lab.copy()
    lab["domain"] = "mininet"
    lab["capture_source"] = lab["session_id"]

    cic = pd.concat([
        load_cic_samples(args.cic2017, "cic2017", args.rows_per_source_label, args.random_state),
        load_cic_samples(args.cic2018, "cic2018", args.rows_per_source_label, args.random_state + 1000),
    ], ignore_index=True)
    missing = set(features) - set(cic.columns)
    if missing:
        raise ValueError(f"CIC thiếu feature: {sorted(missing)}")
    cic_train, cic_validation, cic_test = split_cic(cic, args.random_state)
    train = pd.concat([cic_train, lab[lab["session_id"].isin(lab_split["train"])]], ignore_index=True)
    validation = pd.concat([cic_validation, lab[lab["session_id"].isin(lab_split["validation"])]], ignore_index=True)
    test = pd.concat([cic_test, lab[lab["session_id"].isin(lab_split["test"])]], ignore_index=True)

    model = make_model(args.trees, args.random_state)
    model.fit(
        train[features], train["target"].astype(int),
        classifier__sample_weight=balanced_domain_label_weights(train),
    )
    validation_scores = model.predict_proba(validation[features])[:, 1]
    validation = validation.reset_index(drop=True)
    threshold, calibration = choose_threshold(validation, validation_scores, args.max_domain_fpr)
    test = test.reset_index(drop=True)
    test_scores = model.predict_proba(test[features])[:, 1]
    evaluation = grouped_metrics(test, test_scores, threshold)

    created_at = datetime.now(timezone.utc).isoformat()
    bundle = {
        "pipeline": model,
        "feature_columns": features,
        "task": "binary_detection",
        "classes": {0: "BENIGN", 1: "ATTACK"},
        "created_at": created_at,
        "version": "cic17-18-mininet-binary-1",
        "split_strategy": "stratified_per_capture_source_plus_mininet_session_holdout",
        "decision_threshold": threshold,
        "training_sources": {
            "cic2017_rows": int(train["domain"].eq("cic2017").sum()),
            "cic2018_rows": int(train["domain"].eq("cic2018").sum()),
            "mininet_rows": int(train["domain"].eq("mininet").sum()),
        },
    }
    args.model.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, args.model)
    report = {
        "created_at": created_at,
        "version": bundle["version"],
        "feature_count": len(features),
        "train_rows": int(len(train)),
        "validation_rows": int(len(validation)),
        "test_rows": int(len(test)),
        "calibration": calibration,
        "test": evaluation,
        "training_sources": bundle["training_sources"],
    }
    save_json(report, args.metrics)
    print("Threshold:", threshold)
    print("Validation:", calibration["overall"], "worst_fpr=", calibration["worst_fpr"])
    print("Test overall:", evaluation["overall"])
    print("Test domains:", evaluation["domains"])
    print("Saved:", args.model)


if __name__ == "__main__":
    main()
