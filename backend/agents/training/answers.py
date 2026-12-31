from backend.agents.base import StageSummary


class FeatureSet(StageSummary):
    code: str  # defines add_features(df). Empty if the columns are used as they are


class TrainingSummary(StageSummary):
    best_trial: str  # its name, for example gradient_boosting-3
    reason: str
