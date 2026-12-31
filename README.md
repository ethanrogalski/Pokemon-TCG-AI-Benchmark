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

### Ranking models

```
uv run python league.py                                        # the table so far, from results/league.jsonl
uv run python league.py --dry-run                              # the next pairings and what they should cost
uv run python league.py --play --budget 20 --games 40          # plays, costs money, then shows the table
uv run python league.py --play --players rules,random,search --games 12   # free
```

The default players are the Claude models in `models.PRICES`; `--players a,b,c` chooses others (short names, full IDs, or the free ones). `--budget` is the most dollars to spend this run and is needed with paid models. A game starts only if its estimate fits, but running games can cost more than that. `--parallel` is how many matches run at once (default 4), `--games` how many games to start at most.

Before a match, each model reads the ten decks in `ai-bridge/decks/top10` with the text of every card, in random order, and chooses the one it wants to bring. It doesn't know what the opponent brings and isn't told how the decks do at tournaments. So the rating measures choosing a deck and playing it, as at a real tournament. The choice and its reason are saved. All models think before each answer, at their default effort. Free players bring a random deck.

A match is two games between the same two players. Both keep their decks and change seats after the first game. The next match is between the player with the fewest matches and one it has met least often, of similar rating if there is a choice. Everything is read from `league.jsonl`, so a stopped run goes on where it was, finishing half played matches first. Ctrl+C lets running games finish and be saved; pressing it again gives them up. A turn ends after 60 decisions, because a few Abilities can be used without limit. A game where a model service fails is saved with its cost and stops the league.

The rating is Elo, fitted to all games together (a game's place in the order does not matter). The ratings of all players average 1500. The margin (±) is a 95% range: the true rating is inside it about 19 times in 20. Two players whose ranges overlap may still differ. For that, the last column gives the chance that a player is really stronger than the one below it. A table that shows a warning about mixed setups adds games from a different engine, set of decks or prompt, which are not alike. Games that were aborted or between a player and itself do not count. Below the table stand how often each deck won and which decks each player brought.

`play.py --replay ID --results results/league.jsonl` shows a game of the ranking in the browser. The ten decks are the most played ones of December 2026, each as the exact list that most players brought. `top_decks.py` makes them again from newer tournaments, which starts a new ranking.

Run the tests with `uv run python -m unittest discover tests`. They use no paid calls.

-----

### Credits:

Oliver Rogalski for ptcg-engine, the game engine.
