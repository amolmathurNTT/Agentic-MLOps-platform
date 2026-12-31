"""The programs in the sandbox, on real containers. Needs Podman, but no database and no AWS."""
import csv
import json
import random
import subprocess
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
from running import wait_until

from backend.sandbox import Limits, SandboxCrash, SandboxError, local_container
from backend.sandbox.local_container import LocalContainerSandbox, container, mount
from backend.settings import ROOT, get_settings

COLUMNS = [{"name": n, "kind": k} for n, k in (
    ("customer_id", "number"), ("signup_date", "date"), ("plan", "category"), ("monthly_usage", "number"),
    ("support_tickets", "number"), ("cancel_date", "date"), ("churned", "number"))]
SPLIT = {"columns": COLUMNS, "target": "churned", "entity": "customer_id", "time": None, "problem": "binary_classification",
         "excluded": ["cancel_date", "customer_id"], "previous": False, "test_share": 0.2}
DATA = ROOT / "demo" / "churn.csv"


@pytest.fixture(scope="module")
def sandbox():
    return LocalContainerSandbox(get_settings())


@pytest.fixture(scope="module")
def parts(sandbox, tmp_path_factory):
    return sandbox.run("split", SPLIT, {"data.csv": DATA}, tmp_path_factory.mktemp("split"))


def look(folder: Path, code: str):
    """Read result files with pandas, which only the image has."""
    settings = get_settings()
    done = subprocess.run([*settings.container_command.split(), "run", "--rm", "--network", "none", *mount(folder, "/d"),
                           settings.sandbox_image, "python", "-c",
                           f"import json, pandas as pd\nr = lambda n: pd.read_parquet(f'/d/{{n}}.parquet')\nprint(json.dumps({code}))"],
                          capture_output=True, text=True, timeout=90)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def features(sandbox, parts, tmp_path, body, limits=None):
    box = LocalContainerSandbox(get_settings(), limits) if limits else sandbox
    code = "def add_features(df):\n    df = df.copy()\n" + "".join(f"    {line}\n" for line in body.splitlines()) + "    return df\n"
    return box.run("features", {"code": code}, {"x.parquet": parts.folder / "train_x.parquet"}, tmp_path / "out")


# Isolation

def test_agent_code_cannot_reach_anything(sandbox, parts, tmp_path):
    body = """
import os, socket
def tried(f):
    try: f(); return 1.0
    except OSError: return 0.0
df["net"] = tried(lambda: socket.create_connection(("1.1.1.1", 443), 3))
df["emulator"] = tried(lambda: socket.create_connection(("host.containers.internal", 9297), 3))
df["root"] = tried(lambda: open("/x", "w"))
df["input"] = tried(lambda: open("/in/x", "w"))
df["program"] = tried(lambda: open("/programs/x", "w"))
df["outcome"] = float(any("y" in name.split(".")[0] for name in os.listdir("/in")))
df["secret"] = float(any(word in key for key in os.environ for word in ("AWS", "PASSWORD", "MLFLOW")))
df["is_root"] = float(os.getuid() == 0)"""
    made = features(sandbox, parts, tmp_path, body)
    names = [c["name"] for c in made.result["new_columns"]]
    assert len(names) == 8 and look(made.folder, f"r('x')[{names!r}].max().to_dict()") == dict.fromkeys(names, 0.0)


@pytest.mark.parametrize("body, limits, message", [
    ("import time; time.sleep(60)", Limits(seconds=6), "run out of time|did not finish"),
    ("x = [bytearray(500_000_000) for _ in range(20)]", None, "out of memory"),
    ("open('/out/big', 'wb').write(bytes(30_000_000))", Limits(output_mb=20), "OSError|without a result"),
])
def test_runaway_code_is_stopped(sandbox, parts, tmp_path, body, limits, message):
    with pytest.raises(SandboxError, match=message):
        features(sandbox, parts, tmp_path, body, limits)


def test_a_program_that_is_no_longer_needed_is_stopped(parts, tmp_path, monkeypatch):
    settings, stopped, number = get_settings(), threading.Event(), uuid4()
    monkeypatch.setattr(local_container, "uuid4", lambda: number)

    def running():
        return container(settings, "ps", "--filter", f"name=^mlops-sandbox-{number.hex[:12]}", "--format", "{{.Names}}")
    threading.Thread(target=lambda: (wait_until(running, 60), stopped.set()), daemon=True).start()
    box, start = LocalContainerSandbox(settings, stopped=stopped), time.monotonic()
    with pytest.raises(SandboxError, match="no longer needed"):
        features(box, parts, tmp_path, "import time\ntime.sleep(300)")
    assert stopped.is_set() and not running() and time.monotonic() - start < 60


def test_an_error_names_the_line_but_no_data(sandbox, parts, tmp_path):
    with pytest.raises(SandboxCrash) as caught:
        features(sandbox, parts, tmp_path, "print('row', df['plan'][0])\ndf['plan'].astype(float)")
    assert str(caught.value) == "ValueError in line 4 of your code."
    assert "row" in caught.value.log  # kept apart, for users who approved sampling


# Feature code

@pytest.mark.parametrize("body, message", [
    ("df['x'] = df['monthly_usage'] / df['monthly_usage'].mean()", "depends on other rows"),
    ("df['x'] = df['monthly_usage'].rank()", "depends on other rows"),
    ("df['x'] = range(len(df))", "depends on other rows"),
    ("df = pd.get_dummies(df, columns=['plan']).dropna()", "same rows in the same order"),
    ("df = df.sort_values('monthly_usage')", "same rows in the same order"),
    ("df = 1", "must return a DataFrame"),
    ("df = df[[]]", "between 1 and 200 columns"),
])
def test_feature_code_that_would_mislead_is_refused(sandbox, parts, tmp_path, body, message):
    with pytest.raises(SandboxError, match=message):
        features(sandbox, parts, tmp_path, body)


# Splitting

def test_the_split_is_fair_and_repeatable(sandbox, parts, tmp_path):
    again = sandbox.run("split", SPLIT, {"data.csv": DATA}, tmp_path)
    for folder in (parts.folder, again.folder):
        assert look(folder, "[len(set(r('train_y').key) & set(r('test_y').key)), len(r('train_y')) + len(r('test_y'))]") == [0, 5000]
    keys = "sorted(r('test_y').key)[:50] + [round(r('test_y').y.mean(), 2), round(r('train_y').y.mean(), 2)]"
    assert look(parts.folder, keys) == look(again.folder, keys)
    assert look(parts.folder, keys)[-2:] == [0.25, 0.25]
    assert look(parts.folder, "[list(r('train_x').columns), 'churned' in r('test_all').columns]") == [
        ["signup_date", "plan", "monthly_usage", "support_tickets"], False]


def test_a_new_model_is_tested_on_rows_the_old_one_never_saw(sandbox, parts, tmp_path):
    made = sandbox.run("split", {**SPLIT, "previous": True}, {"data.csv": DATA, "previous.parquet": parts.folder / "train_y.parquet"}, tmp_path / "a")
    (tmp_path / "old").mkdir()
    for name, source in (("old", parts.folder / "train_y.parquet"), ("new", made.folder / "test_y.parquet")):
        (tmp_path / "old" / f"{name}.parquet").write_bytes(source.read_bytes())
    assert look(tmp_path / "old", "[len(set(r('old').key) & set(r('new').key)), len(r('new'))]") == [0, 700]


def test_no_fair_test_is_possible_without_new_rows(sandbox, parts, tmp_path):
    lines = DATA.read_text(encoding="utf-8").splitlines()
    known = set(look(parts.folder, "list(r('train_y').key)"))
    (tmp_path / "data.csv").write_text("\n".join([lines[0], *(x for x in lines[1:] if x.split(",")[0] in known)]), encoding="utf-8")
    with pytest.raises(SandboxError, match="trained on almost all of them"):
        sandbox.run("split", {**SPLIT, "previous": True}, {"data.csv": tmp_path / "data.csv", "previous.parquet": parts.folder / "train_y.parquet"}, tmp_path / "o")


def test_with_a_time_column_the_newest_rows_are_the_test(sandbox, tmp_path):
    made = sandbox.run("split", {**SPLIT, "time": "signup_date"}, {"data.csv": DATA}, tmp_path)
    oldest_test, newest_training = look(made.folder, "[str(r('test_x').signup_date.min()), str(r('train_x').signup_date.max())]")
    assert oldest_test >= newest_training and made.result["by_time"]


# Training, evaluating and watching, for each kind of problem

def make_table(path, problem):
    rng = random.Random(1)
    with path.open("w", newline="", encoding="utf-8") as file:
        out = csv.writer(file)
        out.writerow(["size", "colour", "noise", "y"])
        for _ in range(900):
            size, colour = rng.uniform(0, 10), rng.choice(["red", "blue", "green"])
            value = size * 3 + (5 if colour == "red" else 0) + rng.gauss(0, 2)
            y = {"regression": f"{value:.2f}", "multiclass_classification": ("low", "mid", "top")[min(2, int(value // 12))],
                 "binary_classification": "stays" if value > 9 else "leaves"}[problem]
            out.writerow([f"{size:.2f}" if rng.random() > 0.05 else "", colour, rng.random(), y])


@pytest.mark.parametrize("problem, metric, algorithm, params", [
    ("regression", "mae", "random_forest", {"n_estimators": 50, "max_depth": None, "min_samples_leaf": 5}),
    ("regression", "r2", "linear", {"C": 1.0}),
    ("multiclass_classification", "f1", "gradient_boosting", {"learning_rate": 0.1, "max_iter": 50, "max_leaf_nodes": 15, "l2_regularization": 0.0}),
    ("binary_classification", "recall", "linear", {"C": 1.0}),
])
def test_every_kind_of_problem(sandbox, tmp_path, problem, metric, algorithm, params):
    make_table(tmp_path / "data.csv", problem)
    columns = [{"name": "size", "kind": "number"}, {"name": "colour", "kind": "category"}, {"name": "noise", "kind": "number"},
               {"name": "y", "kind": "number" if problem == "regression" else "category"}]
    cut = sandbox.run("split", {**SPLIT, "columns": columns, "target": "y", "entity": None, "problem": problem, "excluded": []},
                      {"data.csv": tmp_path / "data.csv"}, tmp_path / "split")
    if problem == "binary_classification":
        assert cut.result["labels"] == ["stays", "leaves"]  # the rarer one is what has to be found
    fitted = sandbox.run("fit", {"algorithm": algorithm, "settings": [params], "problem": problem, "by_time": False},
                         {"x.parquet": cut.folder / "train_x.parquet", "y.parquet": cut.folder / "train_y.parquet"}, tmp_path / "fit")
    model, threshold = fitted.folder / "model-0.joblib", fitted.result[0]["threshold"]
    same = {"candidate_x.parquet": cut.folder / "test_x.parquet", "champion_x.parquet": cut.folder / "test_x.parquet",
            "candidate.joblib": model, "champion.joblib": model,
            **{f"{p}_y.parquet": cut.folder / f"{p}_y.parquet" for p in ("train", "test")}}
    judged = sandbox.run("evaluate", {"problem": problem, "metric": metric, "threshold": threshold, "champion": {"threshold": threshold}},
                         same, tmp_path / "evaluate").result
    assert judged["comparison"]["baseline"]["clearly_better"], judged
    assert not judged["comparison"]["champion"]["clearly_better"]  # it is the same model
    assert judged["most_useful_columns"][0]["column"] == "size"


def test_drift_is_found_only_where_it_is(sandbox, parts, tmp_path):
    with (ROOT / "demo" / "churn.csv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))[:600]
    signature = parts.result["signature"]
    same = [{c["name"]: r[c["name"]] or None for c in signature} for r in rows]
    other = [{**r, "plan": "platinum", "monthly_usage": None} for r in same]  # a new value, and a column that stopped arriving
    job = {"signature": signature, "problem": "binary_classification", "threshold": 0.5, "known": [], "psi_limit": 0.2, "min_known": 100}
    found = []
    for number, recent in enumerate((same, other)):
        (tmp_path / "recent.json").write_text(json.dumps(recent), encoding="utf-8")
        found.append(sandbox.run("monitor", job, {"reference.parquet": parts.folder / "train_x.parquet", "recent.json": tmp_path / "recent.json"},
                                 tmp_path / str(number)).result)
    assert found[0]["drift_share"] == 0 and found[0]["scores"] is None
    assert {c["column"] for c in found[1]["columns"] if c["drifted"]} == {"plan", "monthly_usage"}


def test_validation_reports_each_problem(sandbox, tmp_path):
    lines = DATA.read_text(encoding="utf-8").splitlines()
    (tmp_path / "data.csv").write_text("\n".join([lines[0] + ",one", *(f"{x},same" for x in [*lines[1:], lines[1]])]), encoding="utf-8")
    report = sandbox.run("validate", {"columns": [*COLUMNS, {"name": "one", "kind": "category"}], "target": "churned", "entity": "customer_id",
                                      "time": None, "excluded": [], "max_missing_share": 0.5}, {"data.csv": tmp_path / "data.csv"}, tmp_path / "o").result
    assert report["not_used"] == ["cancel_date", "one"] and report["repeated_ids"] == 1 and report["rows"] == 5001
