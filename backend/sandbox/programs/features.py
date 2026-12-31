"""Runs the agent's feature code. The outcome is not in this container."""
import pandas as pd
from common import IN, OUT, Fault, add_features, convert, run


def features(job: dict) -> dict:
    frame, code = pd.read_parquet(IN / "x.parquet"), job["code"]
    if job.get("signature"):
        frame = convert(frame, job["signature"])
    add_features(code, frame.head(200))  # a quick try before the full run
    made = add_features(code, frame)
    # Each row must be worked out from that row alone. Otherwise test rows influence training, and one live row gives other values.
    part = frame.sample(frac=0.5, random_state=1)
    alone, together = add_features(code, part), made.loc[part.index]
    if list(alone.columns) != list(made.columns):
        raise Fault("add_features returns different columns for different rows.")
    try:
        pd.testing.assert_frame_equal(alone, together, check_dtype=False)
    except AssertionError as error:
        raise Fault("The value of a row depends on other rows, for example through an average, a rank or a count over the "
                    "table. Use only values from the same row, or fixed numbers.") from error
    made.to_parquet(OUT / "x.parquet")
    return {"rows": len(made), "removed_columns": [c for c in frame.columns if c not in made.columns],
            "new_columns": [{"name": c, "type": str(made[c].dtype), "missing_share": round(float(made[c].isna().mean()), 4),
                             "distinct": int(made[c].nunique())} for c in made.columns if c not in frame.columns]}


run(features)
