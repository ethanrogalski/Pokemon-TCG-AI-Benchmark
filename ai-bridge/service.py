"""The service that runs the models, and whose account pays: Amazon Bedrock or the Claude Platform."""
import os
from typing import NamedTuple

import anthropic

from models import MODELS

KEYS = {"bedrock": "AWS_BEARER_TOKEN_BEDROCK", "claude": "ANTHROPIC_API_KEY"}
TITLES = {"bedrock": "Amazon Bedrock", "claude": "Claude Platform"}


class ServiceError(Exception):
    """No service can be used with the current settings."""


class Service(NamedTuple):
    name: str
    client: object

    def model_id(self, player):
        return MODELS[self.name].get(player, player)


def choose_service(wanted=None):
    """The service asked for, or the only one that has a key."""
    wanted = wanted or os.environ.get("MODEL_PROVIDER")
    if wanted and wanted not in KEYS:
        raise ServiceError(f"Unknown provider {wanted!r}. Use one of: {', '.join(KEYS)}.")
    ready = [name for name, key in KEYS.items() if os.environ.get(key)]
    if wanted and wanted not in ready:
        raise ServiceError(f"{KEYS[wanted]} is not set. Paste your {TITLES[wanted]} API key into ai-bridge/.env.")
    if not ready:
        raise ServiceError(f"No API key found. Set {' or '.join(KEYS.values())} in ai-bridge/.env.")
    if not wanted and len(ready) > 1:
        raise ServiceError("Both API keys are set. Choose who pays with --provider bedrock or --provider claude.")
    name = wanted or ready[0]
    if name == "claude":
        return Service(name, anthropic.Anthropic(api_key=os.environ[KEYS[name]], max_retries=6))
    return Service(name, anthropic.AnthropicBedrock(max_retries=6))
