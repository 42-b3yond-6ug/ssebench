# Initialize the model selected by the user
# It will check if the model exists in LiteLLM,
# then use the /key/generate API to generate a new key with strict limit.

import difflib
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import final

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


def model_prices(model: str) -> tuple[float, float] | None:
    """The input and output price per token that `models/*.yaml` give `model`, or None without both."""
    for path in sorted(paths.models_dir().glob("*.y*ml")):
        try:
            entries = yaml.safe_load(path.read_text())
        except yaml.YAMLError:
            continue
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and entry.get("model_name") == model:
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


class CallError(BaseModel):
    error_code: str | None = None
    error_message: str | None = None


class CallMetadata(BaseModel):
    status: str | None = None
    error_information: CallError | None = None


class LoggedCall(BaseModel):
    """One model call in the proxy's log."""

    custom_llm_provider: str | None = None
    api_base: str | None = None
    metadata: CallMetadata = CallMetadata()

    def refused_without_credit(self) -> bool:
        """Whether the provider refused the call because the account has no credit left.

        The agent chooses what it sends, and a provider can quote it in an error, so only an answer that no
        request can bring about counts. OpenRouter's 402 does not: it also answers a single request that is too
        expensive, for example through its `max_tokens`. Gemini uses OpenAI's words for a rate limit. The run's own
        budget is refused by the proxy, without a provider.
        """
        error = self.metadata.error_information
        if error is None or not self.custom_llm_provider:
            return False
        if error.error_code == "402":
            return "openrouter" not in f"{self.custom_llm_provider} {self.api_base}"
        _, _, answer = (error.error_message or "").partition("Exception - ")
        match self.custom_llm_provider, error.error_code:
            case "openai", "429":
                return any(words in answer.lower() for words in ("exceeded your current quota", "credit balance"))
            case "anthropic", "400":
                try:
                    body, _ = json.JSONDecoder().raw_decode(answer.removeprefix("b'"))
                    return body["error"]["message"].startswith("Your credit balance is too low")
                except (ValueError, KeyError, TypeError, AttributeError):
                    return False
            case _:
                return False


class CallLog(BaseModel):
    """A run's model calls, the latest first."""

    data: list[LoggedCall]

    def ends_without_credit(self) -> bool:
        """Whether the provider refused a call for want of credit after the last one it answered."""
        for call in self.data:
            if call.refused_without_credit():
                return True
            if call.metadata.status != "failure":
                return False
        return False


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

    def get_spend(self) -> float | None:
        """
        Get total spend of the user, or None if the proxy does not say: the run is over and must be recorded all the same.
        Since we use differernt users for different task, the usage of user is essentially the usage of task.
        """
        url = f"{self.host_url}/user/info"
        for attempt in range(1, SPEND_ATTEMPTS + 1):
            try:
                response = self.client.get(url, params={"user_id": self.user_id}).raise_for_status()
                return UserInfoResult.model_validate_json(response.text).user_info.spend
            except (httpx.HTTPError, ValidationError) as e:
                if attempt == SPEND_ATTEMPTS:
                    logger.error(f"The spend is unknown: the LiteLLM proxy at {self.host_url} did not report it: {e}")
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
        """Whether the run's model calls ended because the provider's account has no credit left.

        The proxy logs a call some seconds after it ended, and the agent had ended by the time of the grade.
        """
        while True:
            # Read first, so that the last answer comes from after the delay.
            waited = time.time() > graded_at + SPEND_SETTLE_SECONDS
            now = datetime.now(UTC)
            params = {
                "user_id": self.user_id,
                "start_date": f"{now - timedelta(days=30):%Y-%m-%d %H:%M:%S}",
                "end_date": f"{now + timedelta(days=1):%Y-%m-%d %H:%M:%S}",
                "sort_by": "startTime",
                "sort_order": "desc",
                "page_size": "50",
            }
            try:
                response = self.client.get(f"{self.host_url}/spend/logs/v2", params=params).raise_for_status()
                calls = CallLog.model_validate_json(response.text)
            except (httpx.HTTPError, ValidationError) as e:
                logger.warning(f"The LiteLLM proxy did not say why the run's last model calls failed: {e}")
                return False
            if calls.ends_without_credit():
                return True
            if waited:
                return False
            time.sleep(1)


@final
class NoModel:
    """Stands in for the model of a run that makes no model calls, such as a reference run.

    It has no proxy key and no spend, so the run needs no provider key.
    """

    model_name: str = NO_MODEL
    api_key: str = ""
    service_url: str = ""

    def get_spend(self) -> float:
        return 0.0
