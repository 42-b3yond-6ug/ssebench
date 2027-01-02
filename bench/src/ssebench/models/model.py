# Initialize the model selected by the user
# It will check if the model exists in LiteLLM,
# then use the /key/generate API to generate a new key with strict limit.

import difflib
import json
import logging
import time
from collections.abc import Iterator
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any, final

import httpx
import yaml
from pydantic import BaseModel, ValidationError

from ssebench import paths, settings, stack
from ssebench.backends import ProxyEndpoint
from ssebench.errors import UserError

logger = logging.getLogger(__name__)

MAX_BUDGET = 10

# The proxy books a call's spend in batches (every 10 seconds unless configured otherwise), so the
# spend of a run that just ended can still read 0.
SPEND_SETTLE_SECONDS = 15

# How often the proxy is asked for a run's spend before it is recorded as unknown, and the seconds between.
# A launch that waited for this run to end restarts the proxy right after it, which takes about half a minute.
SPEND_ATTEMPTS = 45
SPEND_RETRY_SECONDS = 2

# The one small call that asks a provider whether the account has credit left.
CREDIT_CHECK = {"messages": [{"role": "user", "content": "Hello"}], "max_completion_tokens": 16, "num_retries": 0}
CREDIT_CHECK_BUDGET = 0.01
CREDIT_CHECK_SECONDS = 60

# How the providers say that an account has no credit left. OpenAI can add a link to its docs; Gemini says the same of
# a rate limit, with a link of its own.
OPENAI_NO_CREDIT = "You exceeded your current quota, please check your plan and billing details."
OPENAI_DOCS = (
    " For more information on this error, read the docs: "
    "https://platform.openai.com/docs/guides/error-codes/api-errors."
)
ANTHROPIC_NO_CREDIT = (
    "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or purchase "
    "credits."
)
ANTHROPIC_BILLING_ERROR = "billing_error"

# The model name of a run that makes no model calls.
NO_MODEL = "none"


class ModelError(UserError):
    """The model is unknown, or the LiteLLM proxy cannot provide it."""


def model_names() -> set[str]:
    """The names of the models that `models/*.yaml` define."""
    names: set[str] = set()
    for path in sorted(paths.models_dir().glob("*.y*ml")):
        try:
            entries = yaml.safe_load(path.read_text())
        except yaml.YAMLError:
            continue
        if isinstance(entries, list):
            names.update(str(e["model_name"]) for e in entries if isinstance(e, dict) and "model_name" in e)
    return names


def model_entries(model: str) -> Iterator[dict[str, Any]]:
    """What `models/*.yaml` say of `model`, which has several entries when LiteLLM spreads its calls."""
    for path in sorted(paths.models_dir().glob("*.y*ml")):
        try:
            entries = yaml.safe_load(path.read_text())
        except yaml.YAMLError:
            continue
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and entry.get("model_name") == model:
                yield entry


def model_providers(model: str) -> set[str]:
    """LiteLLM's names of the providers that serve `model`, such as `openai`."""
    return {str((entry.get("litellm_params") or {}).get("model")).partition("/")[0] for entry in model_entries(model)}


def model_prices(model: str) -> tuple[float, float] | None:
    """The input and output price per token that `models/*.yaml` give `model`, or None without both."""
    for entry in model_entries(model):
        info = entry.get("model_info") or {}
        prices = info.get("input_cost_per_token"), info.get("output_cost_per_token")
        if all(isinstance(p, int | float) and not isinstance(p, bool) for p in prices):
            return float(prices[0]), float(prices[1])  # pyright: ignore[reportArgumentType]
    return None


def unknown_model(model: str, defined: set[str]) -> ModelError:
    """The error for a model that is not among the `defined` ones, listing them."""
    known = sorted(defined)
    message = f"Unknown model {model!r}"
    if close := difflib.get_close_matches(model, known, n=1):
        message += f" (did you mean {close[0]!r}?)"
    return ModelError(f"{message}. Available models: {', '.join(known)}." if known else f"{message}.")


def require_defined(model: str) -> None:
    """Fail before anything starts when `models/*.yaml` define models and `model` is not one of them.

    Raises:
        ModelError: With the models that are defined.
    """
    defined = model_names()
    if defined and model not in defined:
        raise unknown_model(model, defined)


class UserCreateResult(BaseModel):
    user_id: str
    key: str


class UserInfo(BaseModel):
    spend: float


class UserInfoResult(BaseModel):
    user_id: str
    user_info: UserInfo


def says_no_credit(provider: str, answer: httpx.Response) -> bool:
    """Whether the proxy's `answer` to the `CREDIT_CHECK` is the refusal of a `provider` whose account is empty."""
    try:
        # LiteLLM puts the exception's name before the provider's answer and a remark of its own after it.
        said = answer.json()["error"]["message"].partition("\n\nLiteLLM: ")[0]
        match provider:
            case "openai":
                refusal = f"litellm.RateLimitError: RateLimitError: OpenAIException - {OPENAI_NO_CREDIT}"
                return said in (refusal, refusal + OPENAI_DOCS)
            case "anthropic":
                error = json.loads(said.partition("AnthropicException - ")[2])["error"]
                return error["type"] == ANTHROPIC_BILLING_ERROR or error["message"] == ANTHROPIC_NO_CREDIT
            case _:
                return False
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


class LogPage(BaseModel):
    total_pages: int


@final
class Model:
    def __init__(self, model: str, proxy: ProxyEndpoint | None = None, budget: float = MAX_BUDGET):
        """`proxy` names the LiteLLM proxy of a backend that has its own; the default is the local Compose stack.

        The proxy key is limited to `model` and to `budget` US dollars.
        """
        self.model_name = model
        self.budget = budget
        self.uses_stack = proxy is None
        self.host_url = proxy.host_url if proxy else stack.host_url()
        self.service_url = proxy.service_url if proxy else stack.service_url()

        self.client = httpx.Client(
            headers={
                "Authorization": f"Bearer {settings.litellm_master_key()}",
                "Accept": "application/json",
            }
        )

        try:
            if self.check_existence() is False:
                defined = model_names()
                if model in defined:
                    raise ModelError(
                        f"The LiteLLM proxy at {self.host_url} does not serve model {model!r}, although "
                        "models/*.yaml define it; restart the proxy with `ssebench proxy up`"
                    )
                raise unknown_model(model, defined)
            self.create_user()
        except httpx.HTTPError as e:
            raise ModelError(f"Cannot use the LiteLLM proxy at {self.host_url}: {e}") from e

    def check_existence(self) -> bool:
        # The list, not /models/<name>: a name such as google/gemini-3.8-flash has a slash.
        response = self.client.get(f"{self.host_url}/models")
        if response.status_code != 200:
            return False
        return any(entry.get("id") == self.model_name for entry in response.json().get("data") or [])

    def create_user(self):
        """
        Create a user in LiteLLM.
        This will also create a key for the user.
        """
        url = f"{self.host_url}/user/new"

        data = {
            "models": [self.model_name],
            "max_budget": self.budget,
        }
        response = self.client.post(url, json=data).raise_for_status()
        user_result = UserCreateResult.model_validate_json(response.text)

        self.user_id = user_result.user_id
        self.api_key = user_result.key

    def get_spend(self, attempts: int = SPEND_ATTEMPTS) -> float | None:
        """
        Get total spend of the user, or None if the proxy does not say: the run is over and must be recorded all the same.
        Since we use differernt users for different task, the usage of user is essentially the usage of task.
        """
        url = f"{self.host_url}/user/info"
        for attempt in range(1, attempts + 1):
            try:
                response = self.client.get(url, params={"user_id": self.user_id}).raise_for_status()
                return UserInfoResult.model_validate_json(response.text).user_info.spend
            except (httpx.HTTPError, ValidationError) as e:
                if attempt == attempts:
                    # A caller that makes a single attempt asks again later.
                    level = logging.ERROR if attempts > 1 else logging.DEBUG
                    logger.log(
                        level, f"The spend is unknown: the LiteLLM proxy at {self.host_url} did not report it: {e}"
                    )
                else:
                    time.sleep(SPEND_RETRY_SECONDS)
        return None

    def settled_spend(self, seconds: float = SPEND_SETTLE_SECONDS) -> float | None:
        """The spend, after waiting up to `seconds` for the proxy to book a call that has just ended."""
        deadline = time.monotonic() + seconds
        spend = self.get_spend()
        while spend == 0 and time.monotonic() < deadline:
            time.sleep(1)
            spend = self.get_spend()
        return spend

    def out_of_credit(self, graded_at: float) -> bool:
        """Whether the provider's account has no credit left, after a run that was graded at `graded_at` and failed.

        The proxy's log of the run is only a hint: when it mentions missing credit, one small call with a key of its
        own asks the provider. Any doubt is a no. Only Anthropic and OpenAI have an answer that means nothing else.
        """
        providers = model_providers(self.model_name)
        if len(providers) != 1 or not providers <= {"anthropic", "openai"}:
            return False
        try:
            if not self._log_mentions_credit(graded_at):
                return False
            logger.info(f"The provider may have run out of credit; asking {self.model_name} with one small call")
            return says_no_credit(next(iter(providers)), self._check_credit())
        except (httpx.HTTPError, ValidationError, ValueError) as e:
            logger.warning(f"Could not find out whether the provider's account has credit left: {e}")
            return False

    def _log_mentions_credit(self, graded_at: float) -> bool:
        # The proxy logs a call some seconds after it ended.
        time.sleep(max(0, graded_at + SPEND_SETTLE_SECONDS - time.time()))
        now, page, pages = datetime.now(UTC), 1, 1
        while page <= pages:
            params: dict[str, str | int] = {
                "user_id": self.user_id,
                "start_date": f"{now - timedelta(days=30):%Y-%m-%d %H:%M:%S}",
                "end_date": f"{now + timedelta(days=1):%Y-%m-%d %H:%M:%S}",
                "page": page,
                "page_size": 100,
            }
            log = self.client.get(f"{self.host_url}/spend/logs/v2", params=params).raise_for_status()
            if any(words in log.text for words in (OPENAI_NO_CREDIT, ANTHROPIC_NO_CREDIT, ANTHROPIC_BILLING_ERROR)):
                return True
            page, pages = page + 1, LogPage.model_validate_json(log.text).total_pages
        return False

    def _check_credit(self) -> httpx.Response:
        data = {"models": [self.model_name], "max_budget": CREDIT_CHECK_BUDGET}
        response = self.client.post(f"{self.host_url}/user/new", json=data).raise_for_status()
        user = UserCreateResult.model_validate_json(response.text)
        try:
            return self.client.post(
                f"{self.host_url}/v1/chat/completions",
                headers={"Authorization": f"Bearer {user.key}"},
                json={"model": self.model_name, **CREDIT_CHECK},
                timeout=CREDIT_CHECK_SECONDS,
            )
        finally:
            with suppress(httpx.HTTPError):
                _ = self.client.post(f"{self.host_url}/user/delete", json={"user_ids": [user.user_id]})


@final
class NoModel:
    """Stands in for the model of a run that makes no model calls, such as a reference run.

    It has no proxy key and no spend, so the run needs no provider key.
    """

    model_name: str = NO_MODEL
    api_key: str = ""
    service_url: str = ""

    def get_spend(self, attempts: int = 1) -> float:
        return 0.0
