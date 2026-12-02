"""The judge of `detect` runs, as the CLI sets it up: its model, its own proxy key and its budget.

The judge's key is created apart from the run's key, limited to the judge model and to the judge's
budget, and passed as `SSE_JUDGE` only to the container that runs the evaluator, whose entrypoint
moves it out of the environment before anything else starts. Its spend is recorded as
`judge_spend`, apart from the agent's `spend`.
"""

from __future__ import annotations

import json
import logging

from sse.verdict import TaskKind

from ssebench import settings
from ssebench.backends import ProxyEndpoint
from ssebench.errors import UserError
from ssebench.models import Model, require_defined

logger = logging.getLogger(__name__)

JUDGE_MODEL_ENV = "SSEBENCH_JUDGE_MODEL"
"""The judge model of `detect` runs that do not pass `--judge-model`."""
JUDGE_ENV = "SSE_JUDGE"
"""The judge's model, key, budget and endpoint, as JSON, for the evaluator."""
DEFAULT_JUDGE_BUDGET = 0.5
"""US dollars that one judgment may cost."""
RECOMMENDED_JUDGE = "google/gemini-3.8-flash"


def judge_model(kind: TaskKind, requested: str | None) -> str | None:
    """The judge model of a run of `kind`: `--judge-model`, else `SSEBENCH_JUDGE_MODEL`; None outside `detect`.

    Raises:
        UserError: If a `detect` run has neither, since there is no default judge, or names a model that
            `models/` does not define.
    """
    if kind != "detect":
        if requested:
            logger.warning(f"Only detect runs have a judge; ignoring --judge-model {requested}")
        return None
    model = requested or settings.get(JUDGE_MODEL_ENV)
    if not model:
        raise UserError(
            f"A detect run needs a judge model: pass --judge-model or set {JUDGE_MODEL_ENV}; "
            f"we recommend {RECOMMENDED_JUDGE}, from another model family than the model under test"
        )
    require_defined(model)
    return model


def judge_budget(value: float) -> float:
    if not value > 0:
        raise UserError(f"--judge-budget must be more than 0 US dollars, not {value}")
    return value


class Judge:
    """The judge's own proxy key, limited to its model and its budget."""

    def __init__(self, model: str, budget: float, proxy: ProxyEndpoint | None = None):
        self.key = Model(model, proxy, budget=budget)
        self.budget = budget

    @property
    def model_name(self) -> str:
        return self.key.model_name

    def env(self) -> dict[str, str]:
        """`SSE_JUDGE`, for the environment of the container that runs the evaluator, and no other."""
        settings_json = {
            "model": self.key.model_name,
            "key": self.key.api_key,
            "budget": self.budget,
            "base_url": self.key.service_url,
        }
        return {JUDGE_ENV: json.dumps(settings_json)}

    def spend(self, made_calls: bool) -> float:
        """What the judge's key has cost; waits for the proxy to book calls that were made."""
        return self.key.settled_spend() if made_calls else self.key.get_spend()
