"""Scores the chosen model on the test rows, next to a simple baseline and the model in use."""
import joblib
import numpy as np
import pandas as pd
from common import IN, better, model_input, predict, run, scores
from sklearn.inspection import permutation_importance

ROUNDS = 300


def evaluate(job: dict) -> dict:
    problem, metric = job["problem"], job["metric"]
    y, trained_on = (pd.read_parquet(IN / f"{part}_y.parquet")["y"].to_numpy() for part in ("test", "train"))
    x = pd.read_parquet(IN / "candidate_x.parquet")
    model = joblib.load(IN / "candidate.joblib")
    said = {"candidate": (predict(model, x, problem), job["threshold"])}
    if job["champion"]:
        said["champion"] = (predict(joblib.load(IN / "champion.joblib"), pd.read_parquet(IN / "champion_x.parquet"), problem),
                            job["champion"]["threshold"])
    if problem == "regression":
        said["baseline"] = (np.full(len(y), np.median(trained_on)), None)
    elif problem == "multiclass_classification":
        said["baseline"] = (np.full(len(y), pd.Series(trained_on).mode()[0]), None)
    else:  # the same probability for everyone. Calls everyone positive, except for accuracy, where the common answer is best
        said["baseline"] = (np.full(len(y), trained_on.mean()), 2.0 if metric == "accuracy" and trained_on.mean() < 0.5 else 0.0)

    # Calling everyone positive gives perfect recall, so recall and precision alone cannot show that a model is useful.
    compared = "f1" if metric in ("recall", "precision") else metric
    measured = {name: scores(problem, y, *values) for name, values in said.items()}
    rng, gaps = np.random.default_rng(42), {name: [] for name in said if name != "candidate"}
    for _ in range(ROUNDS):
        rows = rng.integers(0, len(y), len(y))
        if problem != "regression" and len(set(y[rows])) < 2:
            continue
        drawn = {name: scores(problem, y[rows], p[rows], t, only=compared)[compared] for name, (p, t) in said.items()}
        for name in gaps:
            gaps[name].append(better(compared, drawn["candidate"], drawn[name]))
    comparison = {name: {"difference": better(compared, measured["candidate"][compared], measured[name][compared]),
                         "low": float(np.quantile(values, 0.05)), "high": float(np.quantile(values, 0.95)),
                         "clearly_better": bool(np.quantile(values, 0.05) > 0)} for name, values in gaps.items()}
    ready = model_input(x)
    scorer = {"binary_classification": "average_precision", "regression": "neg_mean_absolute_error"}.get(problem, "accuracy")
    importance = permutation_importance(model, ready, y, scoring=scorer, n_repeats=3, random_state=42).importances_mean
    top = sorted(zip(ready.columns, importance), key=lambda pair: -pair[1])[:5]
    return {"metric": metric, "compared_by": compared, "test_rows": len(y), "scores": measured, "comparison": comparison,
            "most_useful_columns": [{"column": c, "importance": round(float(v), 4)} for c, v in top if v > 0]}


run(evaluate)
