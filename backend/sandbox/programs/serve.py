"""The model server. One container per model version, without internet access or logins."""
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import uvicorn
from common import add_features, convert, predict
from fastapi import FastAPI

FOLDER = Path("/model")
bundle, model = json.loads((FOLDER / "bundle.json").read_text(encoding="utf-8")), joblib.load(FOLDER / "model.joblib")
app = FastAPI()


@app.get("/health")
def health() -> dict:
    return {"version": bundle["version"]}


@app.post("/predict")
def answer(rows: list[dict]) -> list[dict]:
    names = [c["name"] for c in bundle["signature"]]
    frame = convert(pd.DataFrame(rows, columns=names), bundle["signature"])
    values = predict(model, add_features(bundle["feature_code"], frame), bundle["problem"])
    if not np.isfinite(values).all():
        raise ValueError("the model returned a value that is not a number")
    if bundle["problem"] == "regression":
        return [{"value": float(v), "label": None} for v in values]
    labels = bundle["labels"]
    if bundle["problem"] == "binary_classification":
        return [{"value": float(v), "label": labels[int(v >= bundle["threshold"])]} for v in values]
    return [{"value": float(v), "label": labels[int(v)]} for v in values]


uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")
