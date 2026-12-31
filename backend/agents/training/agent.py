"""Prepares features and trains models."""
from backend.agents.base import Facts, Job
from backend.integrations.base import ConnectorError

from .answers import FeatureSet, TrainingSummary


def check_features(result: FeatureSet, facts: Facts) -> None:
    if result.status != "blocked" and result.code:
        tried = facts.do("run_code", code=result.code)
        if not tried["worked"]:
            raise ConnectorError(tried["problem"])


def check_training(result: TrainingSummary, facts: Facts) -> None:
    if result.status == "blocked":
        return
    names = [trial.name for trial in facts.records.trials(facts.run_id)]
    if result.best_trial not in names:
        raise ConnectorError(f"There is no trial '{result.best_trial}'. Trials so far: {', '.join(names) or 'none. Use fit first'}.")


JOBS = (
    Job("features", "training.features", FeatureSet, ("run_code",), check_features),
    Job("train", "training.train", TrainingSummary, ("fit", "query"), check_training),
)
