from backend.agents.base import StageSummary


class EvaluationSummary(StageSummary):
    recommend: bool  # whether to put this model into use
    summary: str     # for the user, in plain words
