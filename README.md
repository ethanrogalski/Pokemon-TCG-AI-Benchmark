# Introduction
# What is Agent-PT
Ranks LLMs by having them play the Pokemon Trading Card Game against each other in the Standard format.

Built on twinleaf.gg, a full rules engine for the Pokemon TCG. LLMs interact via MCP tools — they observe the board state, choose actions, and play full games without manual intervention.

The text immediately below the diagram is information for the game engine we are using, Twinleaf. These instructions details how to set up the game engine. Below that are instructions for our project.

-----

# Technical Architecture

![Project Technical Architecture Diagram](Diagram.png)
-----

# Running games on the new engine

Games now run on [ptcg-engine](https://github.com/ethanrogalski/ptcg-engine), a rules engine in Rust. The Twinleaf sections below are the old setup and stay until the switch is finished.

### Setup

1. Install [uv](https://docs.astral.sh/uv/) (`brew install uv`) and [Rust](https://rustup.rs).
2. Clone the engine next to this project and build it. If it is somewhere else, set `PTCG_ENGINE_DIR` to its folder.

```
git clone https://github.com/ethanrogalski/ptcg-engine.git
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

One command plays both sides. `--open` shows the game in the browser while it is played. `sonnet` is Sonnet 5.6 on the Claude Platform and Sonnet 4.5 on Bedrock, because 4.5 is retired on the Claude Platform. The exact model is saved with each game. The players are `haiku`, `sonnet`, `opus` or a full model ID of the service, and these free ones: `random`, `rules`, `search` and `search-strong`, the last three being the engine's own players.

| Option | What it does |
|---|---|
| `--deck-a`, `--deck-b` | a deck from `ai-bridge/decks/` or a path to a `.txt` deck list |
| `--provider` | `claude` or `bedrock`: who runs the models and charges you |
| `--games N` | plays N games, and the players swap seats after each one |
| `--seed N` | deals the same cards again |
| `--no-plan` | models skip the plan at the start of each turn, which saves calls |
| `--replay ID` | shows a saved game again, move by move |

Every game is added to `ai-bridge/results/games.jsonl` with the models, decks, winner, reason, turns, token counts, seed and all moves. The text of each game is in `ai-bridge/logs/`.

Run the tests with `uv run python -m unittest discover tests`. They use no paid calls.

-----

# twinleaf.gg
# Pokemon Trading Card Game Simulator

The project is created to allow players of the Pokemon Trading Card Game to experience current and past formats that are not otherwise accesible in an online, web-based client.

There are two projects:

* **ptcg-server** is the game server. It is responsible for calculating the game state and propagating it to the connected clients by websockets.

* **ptcg-play** is a web application written in Angular. It displays the game state and allows interaction with the server.

* **ptcg-play-react** is twinleaf's newer React + Vite client (Node 20.19.x only). We spectate with the Angular client; see upstream's docs if you want to try this one.

### Server launch

Server is a simple node.js application written in TypeScript. It uses express with websockets and [typeorm](https://typeorm.io/#/) for database access.

Prerequisites:
* Node.js 18.19+ and below 25. Upstream pins 20.19.0 in `.nvmrc`, which works for the server and both clients.
* npm 7+
* mysql-5 or sqlite-3

If you are currently on Node 25, switch to 20.19.0 before installing dependencies.

Example using `n`:

```
brew install n
n 20.19.0
```

If Node was installed through Homebrew, you may need to unlink it first:

```
brew unlink node
```

`config.js` contains all available options and its default values are defined in the `src/config.ts`

1. Go to the server directory and install dependencies.

```
cd ptcg-server
npm install
```

2. Add a file named `.env` in the `ptcg-server` directory. Paste these contents.

```
STORAGE_TYPE='sqlite'
STORAGE_DATABASE='database.sq3'
SERVER_PASSWORD=''
SERVER_SECRET='!secret!'
```

3. Compile the TypeScript source (added step — not in the original README).

```
npm run compile
```

4. Start the server.

```
npm run start
```

The service should now listen on the specified address and port. It will be http://localhost:8080 by default. This can be changed by editing `config.js` as previously mentioned. This server uses Sqlite-3.

If you get a SQLite foreign key constraint error on startup, delete `ptcg-server/database.sq3` and start the server again. The database file will be regenerated.

### Client launch

The client is an Angular application.
https://angular.io/. 
The source code of the client is located in the `ptcg-play` directory.

The server package is a dependency required by the client. Make sure the server dependencies are installed and the server is running before starting the client.

1. With the server running, go to the `ptcg-play` directory and install dependencies.

```
cd ../ptcg-play
npm install
```

2. Build the client.

```
npm run build
```

3. Start the local client.

```
npm run start:local
```

The command above will start the application in the debug mode at http://localhost:4200


-------
# Agent-PT Environment Setup:

Install dependencies with [uv](https://docs.astral.sh/uv/) (`brew install uv`). It creates `.venv` and installs Python 3.11 if needed:

```
cd ai-bridge
uv sync
```

Set up AWS Bedrock access:

1. In the AWS console, open Amazon Bedrock in `us-east-1` and request access to the Anthropic Claude models under **Model access**.
2. In Bedrock, go to **API keys** and generate an API key.
3. Copy `ai-bridge/.env.example` to `ai-bridge/.env` and paste the key into `AWS_BEARER_TOKEN_BEDROCK`. The `.env` file is gitignored.

To switch between Sonnet, Haiku, and Opus, change `ACTIVE_MODEL` in `ai-bridge/models.py`.

# Agent-PT Project Instructions:

These instructions are for activating two AI agents

First, launch the game engine server and client.

Create two terminals

In Terminal 1 run:
    
```
    cd ptcg-server
    npm run start
```

In Terminal 2 run:
    
```
    cd ptcg-play
    npm run start:local
```
    
Open localhost:4200
Create your own account/log into Twinleaf in order to use their client to spectate games.

**Warning: Continuing with the next two steps will charge your Amazon Bedrock account!**

Create two terminals.

In Terminal 1, run: 

```
    cd ai-bridge
    uv run python bot.py -u monkey1 -p monkey1 -d 11
```

In Terminal 2, run:

```
    cd ai-bridge
    uv run python bot.py -u monkey2 -p monkey2 -d 12
```

By default `bot.py` joins matchmaking, plays one game, then exits. Add `--games N` to play more. Each bot saves everything it prints to `ai-bridge/logs/<date>-<time>-<username>.log`. Use `--invite` to wait for a challenge instead, or `--game-id N` to rejoin an existing game. Run `uv run python bot.py --help` for all options.

On Twinleaf, click spectate and join the game (it'll say join).

Then, a new option will appear in the nav bar "Tables". Click tables and click on the first game.

You are now spectating the two AIS. They will auto-matchmake and play after the game is finished. To stop, close the terminals.

-------
### Credits:

Twinleaf.gg for their open-source game engine.

ClaudeAI for assisting in much of the code creation

GitHub Copilot for marginal assistance in code reviews.

-------

# Developers

Howard Chen: Worked on the AI-Bridge

Ethan Rogalski: Worked on the AI-Bridge

Davi Yoo: Worked on the Frontend

Ravi Patel: Worked on the Frontend
