"""Trains one algorithm with several settings and scores each one by cross-validation on the training rows."""
import joblib
import numpy as np
import pandas as pd
from common import IN, OUT, model_input, predict, run, scores
from sklearn import ensemble, linear_model
from sklearn.base import clone
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.metrics import precision_recall_curve
from sklearn.model_selection import KFold, StratifiedKFold, TimeSeriesSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

SEED, FOLDS = 42, 5


def estimator(algorithm: str, regression: bool, params: dict):
    if algorithm == "linear":
        return linear_model.Ridge(alpha=1 / params["C"]) if regression else linear_model.LogisticRegression(C=params["C"], max_iter=2000)
    if algorithm == "random_forest":
        kind = ensemble.RandomForestRegressor if regression else ensemble.RandomForestClassifier
        return kind(**params, n_jobs=2, random_state=SEED)
    kind = ensemble.HistGradientBoostingRegressor if regression else ensemble.HistGradientBoostingClassifier
    return kind(**params, random_state=SEED)


def build(algorithm: str, regression: bool, params: dict, x: pd.DataFrame):
    """Filling and encoding are part of the model, so they only ever learn from the rows it is trained on."""
    numbers = [c for c in x.columns if pd.api.types.is_numeric_dtype(x[c])]
    texts = [c for c in x.columns if c not in numbers]
    fill = SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True)
    prepare = ColumnTransformer([
        ("numbers", make_pipeline(fill, StandardScaler()), numbers),
        ("texts", make_pipeline(SimpleImputer(strategy="constant", fill_value="(empty)", missing_values=np.nan), OneHotEncoder(
            handle_unknown="infrequent_if_exist", min_frequency=10, max_categories=30, sparse_output=False)), texts)])
    return make_pipeline(prepare, estimator(algorithm, regression, params))


def best_threshold(actual, probability) -> float:
    precision, recall, thresholds = precision_recall_curve(actual, probability)
    return float(thresholds[np.argmax((2 * precision * recall / np.maximum(precision + recall, 1e-9))[:-1])])


def fit(job: dict) -> list[dict]:
    x, problem = model_input(pd.read_parquet(IN / "x.parquet")), job["problem"]
    y = pd.read_parquet(IN / "y.parquet")["y"]
    regression = problem == "regression"
    folds = (TimeSeriesSplit(FOLDS) if job["by_time"] else KFold(FOLDS, shuffle=True, random_state=SEED) if regression
             else StratifiedKFold(FOLDS, shuffle=True, random_state=SEED))
    results = []
    for number, params in enumerate(job["settings"]):
        model, parts = build(job["algorithm"], regression, params, x), []
        for train, held_out in folds.split(x, y):
            if not regression and y.iloc[train].nunique() < y.nunique():
                continue  # early periods may not contain every outcome yet
            fitted = clone(model).fit(x.iloc[train], y.iloc[train])
            parts.append((y.iloc[held_out].to_numpy(), predict(fitted, x.iloc[held_out], problem)))
        threshold = None
        if problem == "binary_classification":
            parts = [part for part in parts if len(set(part[0])) == 2]
            threshold = best_threshold(*(np.concatenate(v) for v in zip(*parts)))
        each = [scores(problem, actual, said, threshold) for actual, said in parts]
        joblib.dump(model.fit(x, y), OUT / f"model-{number}.joblib", compress=3)
        results.append({"threshold": threshold, "scores": {
            m: {"mean": float(np.mean([e[m] for e in each])), "spread": float(np.std([e[m] for e in each]))} for m in each[0]}})
    return results


run(fit)
