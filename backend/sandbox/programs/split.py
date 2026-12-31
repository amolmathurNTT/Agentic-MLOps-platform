"""Divides the data into training and test rows. Outcomes go to separate files, so feature code never sees them."""
import numpy as np
import pandas as pd
from common import IN, OUT, Fault, convert, run

SEED = 42
YES = ("1", "t", "true", "yes", "y")


def outcomes(raw: pd.Series, problem: str) -> tuple[pd.Series, list[str]]:
    if problem == "regression":
        return pd.to_numeric(raw, errors="coerce"), []
    counts = raw.value_counts()
    labels = sorted(counts.index)
    if problem == "binary_classification":
        if len(labels) != 2:
            raise Fault(f"The outcome has {len(labels)} different values, but a yes/no prediction needs exactly 2.")
        yes = [label for label in labels if label.lower() in YES]
        positive = yes[0] if len(yes) == 1 else counts.idxmin()  # otherwise the rarer outcome is the one to find
        labels = [next(label for label in labels if label != positive), positive]
    return raw.map({label: float(i) for i, label in enumerate(labels)}), labels


def pick_test(keys: pd.DataFrame, wanted: int) -> set:
    """Random keys, with each outcome represented in proportion. The same data always gives the same choice."""
    keys = keys.sort_values("key")
    if keys["y"].nunique() > 20:
        return set(keys["key"].sample(wanted, random_state=SEED))
    share = wanted / len(keys)
    return set().union(*(group["key"].sample(max(1, round(share * len(group))), random_state=SEED) for _, group in keys.groupby("y")))


def split(job: dict) -> dict:
    raw = pd.read_csv(IN / "data.csv", dtype=str, keep_default_na=False, na_values=[""])
    y, labels = outcomes(raw[job["target"]], job["problem"])
    raw, y = raw[y.notna()].reset_index(drop=True), y[y.notna()].reset_index(drop=True)
    columns = [c for c in job["columns"] if c["name"] != job["target"]]
    everything = convert(raw, columns)
    entity = job["entity"]
    row_ids = pd.util.hash_pandas_object(raw, index=False).map(lambda h: f"{h:016x}")
    key = raw[entity].fillna(row_ids) if entity else row_ids
    seen = set(pd.read_parquet(IN / "previous.parquet")["key"]) if job["previous"] else set()
    free = ~key.isin(seen)  # rows the model in use was not trained on, so that both models get a fair test
    free_keys = pd.DataFrame({"key": key, "y": y})[free].drop_duplicates("key")
    wanted = round(job["test_share"] * key.nunique())
    if seen:
        wanted = min(wanted, round(0.7 * len(free_keys)))
    if wanted < 50 or len(free_keys) < wanted:
        raise Fault("There are not enough rows for a fair test." + (
            " The model in use was trained on almost all of them. Try again when there is more new data." if seen else ""))
    if job["time"]:
        when = everything[job["time"]]
        order = np.argsort(when.fillna(when.min()).to_numpy(), kind="stable")  # oldest first
        raw, y, key, free, everything = (v.iloc[order].reset_index(drop=True) for v in (raw, y, key, free, everything))
        chosen = set(key[free].drop_duplicates(keep="last").tail(wanted))
    else:
        chosen = pick_test(free_keys, wanted)
    test = key.isin(chosen)
    if job["problem"] != "regression" and (y[test].nunique() < len(labels) or y[~test].nunique() < len(labels)):
        raise Fault("An outcome is missing from the training or the test rows. More data is needed.")
    signature = [c for c in columns if c["name"] not in job["excluded"]]
    if not signature:
        raise Fault("No columns are left to learn from.")
    names = [c["name"] for c in signature]
    for part, rows in (("train", ~test), ("test", test)):
        everything.loc[rows, names].reset_index(drop=True).to_parquet(OUT / f"{part}_x.parquet")
        pd.DataFrame({"key": key[rows], "y": y[rows]}).reset_index(drop=True).to_parquet(OUT / f"{part}_y.parquet")
    everything[test].reset_index(drop=True).to_parquet(OUT / "test_all.parquet")  # the model in use may need other columns
    return {"train_rows": int((~test).sum()), "test_rows": int(test.sum()), "labels": labels, "signature": signature,
            "by_time": bool(job["time"]), "rows_unknown_to_model_in_use": len(free_keys) if seen else None}


run(split)
