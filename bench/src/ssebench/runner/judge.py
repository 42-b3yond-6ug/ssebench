"""The judge of `detect` runs graded by the judge (`--detect-grader judge`), as the CLI sets it up: its model, its
own proxy key and its budget.

The judge's key is created apart from the run's key, limited to the judge model, to the judge's
budget and to the one route the judge calls. It reaches only the container that runs the evaluator, as a 0600 file in the run directory
(`JUDGE_SETTINGS_FILE`) that its entrypoint reads and deletes before anything else starts; never as an
environment variable, which `docker exec` sessions inherit. Its spend is recorded as `judge_spend`,
apart from the agent's `spend`.
"""

from __future__ import annotations

import json
import logging
import math
import time

from sse.verdict import DetectGrader, TaskKind

from ssebench import settings
from ssebench.backends import ProxyEndpoint
from ssebench.errors import UserError
from ssebench.models import Model, model_prices, require_defined

logger = logging.getLogger(__name__)

JUDGE_MODEL_ENV = "SSEBENCH_JUDGE_MODEL"
"""The judge model of `detect` runs that do not pass `--judge-model`."""
DEFAULT_JUDGE_BUDGET = 0.5
"""US dollars that one judgment may cost."""
RECOMMENDED_JUDGE = "google/gemini-3.8-flash"
JUDGE_ROUTES = ("/chat/completions",)
"""The only proxy route that the evaluator's judge calls."""
JUDGE_SPEND_SETTLE_SECONDS = 30
"""How long to wait for the proxy to book the judge's calls."""


def judge_model(kind: TaskKind, grader: DetectGrader, requested: str | None) -> str | None:
    """The judge model of a run of `kind`: `--judge-model`, else `SSEBENCH_JUDGE_MODEL`; None unless the run is a
    `detect` run graded by the judge.

    Raises:
        UserError: If such a run has neither, since there is no default judge, or names a model that `models/` does
            not define.
    """
    if kind != "detect" or grader != "judge":
        if requested:
            logger.warning(
                f"Only detect runs with --detect-grader judge have a judge; ignoring --judge-model {requested}"
            )
        return None
    model = requested or settings.get(JUDGE_MODEL_ENV)
    if not model:
        raise UserError(
            f"A detect run graded by the judge needs a judge model: pass --judge-model or set {JUDGE_MODEL_ENV}; "
            f"we recommend {RECOMMENDED_JUDGE}, from another model family than the model under test"
        )
    require_defined(model)
    if model_prices(model) is None:
        raise UserError(
            f"Judge model {model} has no input_cost_per_token and output_cost_per_token in models/, so its budget "
            "could not be enforced"
        )
    return model


def judge_budget(value: float) -> float:
    if not (math.isfinite(value) and value > 0):
        raise UserError(f"--judge-budget must be more than 0 US dollars, not {value}")
    return value


class Judge:
    """The judge's own proxy key, limited to its model and its budget."""

    def __init__(self, model: str, budget: float, proxy: ProxyEndpoint | None = None):
        self.key = Model(model, proxy, budget=budget, routes=JUDGE_ROUTES)
        self.budget = budget
        self.prices = model_prices(model)

    @property
    def model_name(self) -> str:
        return self.key.model_name

    def settings(self) -> str:
        """The judge's settings, as JSON, for the evaluator of the run and no other process."""
        prices = self.prices or (None, None)
        return json.dumps(
            {
                "model": self.key.model_name,
                "key": self.key.api_key,
                "budget": self.budget,
                "base_url": self.key.service_url,
                "input_cost_per_token": prices[0],
                "output_cost_per_token": prices[1],
            }
        )

    def spend(self, judged_cost: float, seconds: float = JUDGE_SPEND_SETTLE_SECONDS) -> float:
        """What the judge's key has cost.

        `judged_cost` is the cost of every call, as the evaluator counted it from the proxy's answers. The
        proxy books spend in batches, so it is asked again until its total reaches that, and the larger of the
        two is recorded: the last call is never left out because it was not booked yet. `judged_cost` also stands
        when the proxy does not say.
        """
        deadline = time.monotonic() + seconds
        spend = self.key.get_spend()
        # The evaluator rounds its total on output; a tolerance with a floor absorbs that.
        settled = judged_cost - max(1e-5, judged_cost * 1e-6)
        while spend is not None and spend < settled and time.monotonic() < deadline:
            time.sleep(1)
            spend = self.key.get_spend()
        return judged_cost if spend is None else max(spend, judged_cost)
