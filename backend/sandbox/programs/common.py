"""Shared by the programs in the sandbox and by the model server."""
import json
import sys
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

IN, OUT = Path("/in"), Path("/out")
MAX_COLUMNS = 200


class Fault(Exception):
    """Something the user or the agent can correct. The message holds no data values."""


def run(program) -> None:
    """Call `program(job)` and save its result, or what went wrong."""
    job = json.loads((IN / "job.json").read_text(encoding="utf-8"))
    try:
        result = {"result": program(job)}
    except Fault as error:
        result = {"fault": str(error)}
    except MemoryError:
        result = {"fault": "The sandbox ran out of memory."}
    except Exception as error:
        traceback.print_exc()  # to the log. It may hold data values, so it is not part of the result
        lines = [f.lineno for f in traceback.extract_tb(error.__traceback__) if f.filename == "<agent>"]
        result = {"crash": type(error).__name__, "line": lines[-1] if lines else None}
    (OUT / "result.json").write_text(json.dumps(result, default=float), encoding="utf-8")
    sys.exit(0 if "result" in result else 1)


def convert(frame: pd.DataFrame, columns: list[dict]) -> pd.DataFrame:
    """Give each column its real type: number, date or category."""
    out = {}
    for column in columns:
        values, name = frame[column["name"]], column["name"]
        if column["kind"] == "number":
            out[name] = pd.to_numeric(values, errors="coerce").astype("float64")
        elif column["kind"] == "date":
            out[name] = pd.to_datetime(values, errors="coerce", utc=True, format="ISO8601").dt.tz_localize(None).astype("datetime64[us]")
        else:
            out[name] = values.astype(object).where(values.notna(), None).map(lambda v: None if v is None else str(v)).astype("str")
    return pd.DataFrame(out, index=frame.index)


def add_features(code: str, frame: pd.DataFrame) -> pd.DataFrame:
    """Run the agent's `add_features`. The result has one row per input row, in the same order."""
    if not code:
        return frame
    space = {"pd": pd, "np": np}
    exec(compile(code, "<agent>", "exec"), space)
    if not callable(space.get("add_features")):
        raise Fault("The code must define a function add_features(df).")
    made = space["add_features"](frame.copy())
    if not isinstance(made, pd.DataFrame):
        raise Fault("add_features must return a DataFrame.")
    if len(made) != len(frame) or not made.index.equals(frame.index):
        raise Fault("add_features must return the same rows in the same order. Do not remove, add or sort rows.")
    if not 0 < made.shape[1] <= MAX_COLUMNS or made.columns.has_duplicates:
        raise Fault(f"add_features must return between 1 and {MAX_COLUMNS} columns with different names.")
    made.columns = [str(name) for name in made.columns]
    for name in made.columns:
        values = made[name]
        if pd.api.types.is_bool_dtype(values) or pd.api.types.is_numeric_dtype(values):
            made[name] = values.astype("float64").replace([np.inf, -np.inf], np.nan)
        elif not pd.api.types.is_datetime64_any_dtype(values):
            made[name] = values.astype(object).where(values.notna(), None).map(lambda v: None if v is None else str(v)).astype("str")
    return made


def model_input(frame: pd.DataFrame) -> pd.DataFrame:
    """Dates become days, because models need numbers."""
    dates = {name: (frame[name] - pd.Timestamp("2000-01-01")).dt.total_seconds() / 86400
             for name in frame.columns if pd.api.types.is_datetime64_any_dtype(frame[name])}
    return frame.assign(**dates)


def predict(model, frame: pd.DataFrame, problem: str) -> np.ndarray:
    """Probability of the positive outcome, the class number, or the amount."""
    if problem == "binary_classification":
        return model.predict_proba(model_input(frame))[:, 1]
    return model.predict(model_input(frame))


def scores(problem: str, actual, predicted, threshold: float | None = None, only: str | None = None) -> dict[str, float]:
    """All scores for this kind of problem, or `only` one of them."""
    from sklearn import metrics as m
    actual, predicted = np.asarray(actual), np.asarray(predicted)
    if problem == "regression":
        ways = {"mae": m.mean_absolute_error, "rmse": m.root_mean_squared_error, "r2": m.r2_score}
    elif problem == "multiclass_classification":
        ways = {"f1": lambda a, p: m.f1_score(a, p, average="macro", zero_division=0), "accuracy": m.accuracy_score}
    else:
        def said(score, **options):
            return lambda a, p: score(a, p >= threshold, **options)
        ways = {"average_precision": m.average_precision_score, "roc_auc": m.roc_auc_score, "f1": said(m.f1_score, zero_division=0),
                "recall": said(m.recall_score, zero_division=0), "precision": said(m.precision_score, zero_division=0),
                "accuracy": said(m.accuracy_score)}
    return {name: float(way(actual, predicted)) for name, way in ways.items() if only in (None, name)}


def better(metric: str, new: float, old: float) -> float:
    """How much better `new` is than `old`. Errors should be low, everything else high."""
    return old - new if metric in ("mae", "rmse") else new - old
