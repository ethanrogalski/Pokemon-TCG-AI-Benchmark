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

# Dollars per million tokens: input, output, cache read, 5-minute cache write. Claude Platform model IDs.
# From platform.claude.com/docs/en/about-claude/pricing, read 2026-12-31. These are the league's default players.
PRICES = {
    "claude-fable-5-2": (8, 40, 0.20, 10),
    "claude-fable-5-1": (10, 50, 0.25, 12.5),
    "claude-fable-5": (10, 50, 1, 12.5),
    "claude-opus-5-6": (4, 20, 0.20, 5),
    "claude-opus-5-5": (4, 20, 0.20, 5),
    "claude-opus-5": (5, 25, 0.5, 6.25),
    "claude-opus-4-8": (5, 25, 0.5, 6.25),
    "claude-opus-4-7": (5, 25, 0.5, 6.25),
    "claude-opus-4-6": (5, 25, 0.5, 6.25),
    "claude-opus-4-5": (5, 25, 0.5, 6.25),
    "claude-sonnet-5-6": (2, 10, 0.10, 2.5),
    "claude-sonnet-5-5": (2, 10, 0.10, 2.5),
    "claude-sonnet-5": (2, 10, 0.20, 2.5),
    "claude-sonnet-4-6": (3, 15, 0.3, 3.75),
    "claude-haiku-5-5": (0.1, 0.5, 0.01, 0.125),
    "claude-haiku-4-5": (1, 5, 0.1, 1.25),
}
