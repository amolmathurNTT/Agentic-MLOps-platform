from backend.agents.base import StageSummary


class DataFindings(StageSummary):
    excluded_columns: list[str]  # never used for training


class ValidationSummary(StageSummary):
    excluded_columns: list[str]  # not used for training, on top of the ones in the plan
