"""Checks the saved copy of the table."""
import pandas as pd
from common import IN, convert, run


def gives_away(raw: pd.Series, target: pd.Series) -> str | None:
    """Finds columns that say the outcome itself, which would not be known yet when a prediction is needed."""
    known = target.notna()
    column, outcome = raw[known], target[known]
    if not 2 <= outcome.nunique() <= 20:
        return None

    def decides(groups: pd.Series, outcome: pd.Series) -> bool:
        """Every group has one outcome only, and is too large for that to be chance."""
        sizes, outcomes = groups.value_counts(), outcome.groupby(groups).nunique()
        return len(sizes) > 1 and sizes.min() >= 20 and outcomes.max() == 1 and outcome.nunique() > 1

    if decides(column.isna(), outcome):
        return "gives the outcome away: it is filled in for one outcome only"
    filled = column.notna()
    if decides(column[filled], outcome[filled]):
        return "gives the outcome away: each value always has the same outcome"
    return None


def validate(job: dict) -> dict:
    raw = pd.read_csv(IN / "data.csv", dtype=str, keep_default_na=False, na_values=[""])
    kept = [c for c in job["columns"] if c["name"] not in (*job["excluded"], job["target"])]
    data, report, dropped = convert(raw, kept), [], []
    for column in kept:
        name, values = column["name"], data[column["name"]]
        missing, distinct = float(values.isna().mean()), int(values.nunique())
        unreadable = int((values.isna() & raw[name].notna()).sum())
        problems = []
        if missing > job["max_missing_share"]:
            problems.append(f"empty in {missing:.0%} of the rows, more than the limit of {job['max_missing_share']:.0%}")
        if distinct < 2:
            problems.append("has a single value, so nothing can be learned from it")
        if column["kind"] == "category" and distinct > 50 and distinct > 0.5 * len(raw):
            problems.append("almost every row has a different text")
        if leak := gives_away(raw[name], raw[job["target"]]):
            problems.append(leak)
        if problems and name != job["time"]:
            dropped.append(name)
        report.append({"column": name, "kind": column["kind"], "missing_share": round(missing, 4), "distinct": distinct,
                       "unreadable_values": unreadable, "problems": problems})
    entity = job["entity"]
    return {"rows": len(raw), "columns": report, "not_used": dropped,
            "rows_without_outcome": int(raw[job["target"]].isna().sum()),
            "repeated_ids": int(raw[entity].dropna().duplicated().sum()) if entity else 0,
            "usable_columns": len(kept) - len(dropped)}


run(validate)
