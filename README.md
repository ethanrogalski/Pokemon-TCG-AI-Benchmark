# Agent-PT

Ranks LLMs by having them play the Pokémon Trading Card Game against each other in the Standard format.

The rules come from [ptcg-engine](https://github.com/ethanrogalski/ptcg-engine), a simulator written in Rust. For each decision the engine lists the legal options, the model sees the board and picks one, and the result of every game is saved.

-----

# Running games

### Setup

1. Install [uv](https://docs.astral.sh/uv/) (`brew install uv`) and [Rust](https://rustup.rs).
2. Clone the engine next to this project and build it. The engine repository is private, so you need access to it. If it is somewhere else, set `PTCG_ENGINE_DIR` to its folder.

```
git clone -b agent-pt https://github.com/ethanrogalski/ptcg-engine.git
cd ptcg-engine
cargo build --release -p viewer
```

3. In `ai-bridge`, run `uv sync`, copy `.env.example` to `.env` and paste an API key into it. Free players don't need a key.

| Service | Line in `.env` | Where the key comes from |
|---|---|---|
| Claude Platform | `ANTHROPIC_API_KEY` | [platform.claude.com](https://platform.claude.com), API keys |
| Amazon Bedrock | `AWS_BEARER_TOKEN_BEDROCK` | Bedrock console, API keys |

With both keys filled in, add `--provider claude` or `--provider bedrock` to choose which account pays. Setting `MODEL_PROVIDER` in `.env` makes that choice permanent.

### Play

```
cd ai-bridge
uv run python play.py --a random --b rules --open      # free
uv run python play.py --a haiku --b sonnet --open      # charges your Claude Platform or Bedrock account
```

Or choose the players in the browser:

```
uv run python play.py --ui
```

"New game" lists the models next to the engine's own players and `human`, so you can also play against a model yourself. A game starts, and starts to cost money, when you press Start. "Stop game" ends it. Keep the command running while you play. The page of any other `play.py` game can start games in the same way. The `viewer` program by itself has no models.

One command plays both sides. `--open` shows the game in the browser while it is played. `sonnet` is Sonnet 5.6 on the Claude Platform and Sonnet 4.5 on Bedrock, because 4.5 is retired on the Claude Platform. The exact model is saved with each game. The players are `haiku`, `sonnet`, `opus` or a full model ID of the service, and these free ones: `random`, `rules`, `search` and `search-strong`, the last three being the engine's own players.

| Option | What it does |
|---|---|
| `--deck-a`, `--deck-b` | a deck from `ai-bridge/decks/` or a path to a `.txt` deck list |
| `--provider` | `claude` or `bedrock`: who runs the models and charges you |
| `--ui` | only opens the page |
| `--games N` | plays N games, and the players swap seats after each one |
| `--seed N` | deals the same cards again |
| `--no-plan` | models skip the plan at the start of each turn, which saves calls |
| `--replay ID` | shows a saved game again, move by move |

Every game is added to `ai-bridge/results/games.jsonl` with the models, decks, winner, reason, turns, token counts, seed and all moves. The text of each game is in `ai-bridge/logs/`.

Run the tests with `uv run python -m unittest discover tests`. They use no paid calls.

-----

### Credits:

Oliver Rogalski for ptcg-engine, the game engine.

ClaudeAI for assisting in much of the code creation

GitHub Copilot for marginal assistance in code reviews.

-------

# Developers

Howard Chen: Worked on the AI-Bridge

Ethan Rogalski: Worked on the AI-Bridge

Davi Yoo: Worked on the Frontend

Ravi Patel: Worked on the Frontend
