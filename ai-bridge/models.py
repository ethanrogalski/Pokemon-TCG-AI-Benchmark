# List of models for agents to use
# Using AWS Bedrock cross-region inference IDs (us.anthropic.* prefix)

# -------------CLAUDE--------------
HAIKU = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
SONNET = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
OPUS = "us.anthropic.claude-opus-4-7"

# Short names for play.py, by the service that runs the model. Any other full model ID works too.
MODELS = {
    "bedrock": {"haiku": HAIKU, "sonnet": SONNET, "opus": OPUS},
    # Sonnet 4.5 is retired on the Claude Platform, so "sonnet" is a newer model there.
    "claude": {"haiku": "claude-haiku-4-5", "sonnet": "claude-sonnet-5-6", "opus": "claude-opus-4-7"},
}

# Active model used by the old twinleaf bot (bot.py)
ACTIVE_MODEL = HAIKU


# Info for decks
# -------------monkey1-------------
# 13 - fighter lucario
# 11 - dragapult
# ---------------monkey2-------------
# 12 - dragapult
# 10 - fighter lucario

