"""Compares recent inputs with the training data, and recent predictions with what really happened."""
import json

import numpy as np
import pandas as pd
from common import IN, convert, run, scores


def shares(values: pd.Series, groups: list) -> np.ndarray:
    counts = values.value_counts()
    found = np.array([counts.get(g, 0) for g in groups], dtype=float)
    return np.append(found, len(values) - found.sum()) / len(values)  # the rest: empty, or not seen in training


def psi(before: np.ndarray, after: np.ndarray) -> float:
    before, after = np.clip(before, 1e-3, None), np.clip(after, 1e-3, None)
    return float(((after - before) * np.log(after / before)).sum())


def drift(before: pd.Series, after: pd.Series, kind: str) -> float:
    if kind == "category":
        groups = before.value_counts().head(20).index.tolist()
        return psi(shares(before, groups), shares(after, groups))
    before, after = (v.astype("datetime64[us]").astype("int64").where(v.notna()).astype(float) if kind == "date" else v for v in (before, after))
    edges = np.unique(before.quantile(np.linspace(0.1, 0.9, 9)).dropna())
    cut = lambda v: pd.Series(np.where(v.isna(), -1, np.digitize(v, edges)))  # noqa: E731
    groups = list(range(len(edges) + 1))
    return psi(shares(cut(before), groups), shares(cut(after), groups))


def monitor(job: dict) -> dict:
    before = pd.read_parquet(IN / "reference.parquet")
    after = convert(pd.DataFrame(json.loads((IN / "recent.json").read_text(encoding="utf-8")),
                                 columns=[c["name"] for c in job["signature"]]), job["signature"])
    columns = [{"column": c["name"], "psi": round(drift(before[c["name"]], after[c["name"]], c["kind"]), 4)} for c in job["signature"]]
    for column in columns:
        column["drifted"] = column["psi"] > job["psi_limit"]
    result = {"rows": len(after), "columns": columns, "drift_share": sum(c["drifted"] for c in columns) / len(columns), "scores": None}
    known = pd.DataFrame(job["known"], columns=["predicted", "actual"])
    enough = len(known) >= job["min_known"] and (job["problem"] == "regression" or known["actual"].value_counts().min() >= 10
                                                 and known["actual"].nunique() > 1)
    if enough:
        result["scores"] = scores(job["problem"], known["actual"], known["predicted"], job["threshold"])
    return {**result, "rows_with_known_outcome": len(known)}


run(monitor)
