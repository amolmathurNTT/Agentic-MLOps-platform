"""What the Training agent may train, and within which limits."""
from pydantic import BaseModel, ConfigDict, Field


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Linear(_Params):
    C: float = Field(default=1.0, ge=1e-4, le=1e3, description="Lower values give a simpler model")


class RandomForest(_Params):
    n_estimators: int = Field(default=200, ge=20, le=500)
    max_depth: int | None = Field(default=None, ge=2, le=30)
    min_samples_leaf: int = Field(default=5, ge=1, le=200)


class GradientBoosting(_Params):
    learning_rate: float = Field(default=0.1, ge=0.01, le=0.5)
    max_iter: int = Field(default=100, ge=20, le=500)
    max_leaf_nodes: int = Field(default=31, ge=4, le=127)
    l2_regularization: float = Field(default=0.0, ge=0, le=100)


ALGORITHMS: dict[str, type[_Params]] = {"linear": Linear, "random_forest": RandomForest, "gradient_boosting": GradientBoosting}
