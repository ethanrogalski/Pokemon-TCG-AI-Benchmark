"""Plays games between two players and saves every result.

    uv run python play.py --a haiku --b haiku            # two models, costs money
    uv run python play.py --a random --b rules           # free
    uv run python play.py --replay <game id from results/games.jsonl>
"""
import argparse
import hashlib
import json
import random
import sys
import time
import webbrowser
from contextlib import redirect_stdout
from pathlib import Path

from dotenv import load_dotenv

import board
from engine import Engine, EngineError
from models import MODELS
from players import ModelPlayer, ModelStopped, RandomPlayer
from service import KEYS, TITLES, ServiceError, choose_service

HERE = Path(__file__).resolve().parent
PILOTS = ("rules", "search", "search-strong")  # played by the engine itself, free
MAX_DECISIONS = 3000


class Tee:
    """Copies everything printed into the log file at once, so a crash loses nothing."""

    def __init__(self, stream, log):
        self._stream, self._log = stream, log

    def write(self, text):
        self._log.write(text)
        self._log.flush()
        return self._stream.write(text)

    def flush(self):
        self._stream.flush()


def read_deck(name):
    path = Path(name) if name.endswith(".txt") else HERE / "decks" / f"{name}.txt"
    if not path.exists():
        sys.exit(f"No deck list at {path}")
    return path.read_text(encoding="utf-8")


def is_pilot(player):
    return player in PILOTS


def is_model(player):
    return player != "random" and not is_pilot(player)


def make_player(name, deck, cards, seed, plan, service):
    if is_pilot(name):
        return None
    if name == "random":
        return RandomPlayer(seed)
    return ModelPlayer(service.client, service.model_id(name), board.parse_deck(deck, cards), cards, plan)


def play_game(engine, names, deck_names, seed, plan, service=None, on_start=lambda game: None):
    """One game. `names` and `deck_names` go by seat. Returns the record that is saved."""
    decks = [read_deck(d) for d in deck_names]
    game = engine.new_game(decks, ["human" if not is_pilot(n) else n for n in names], seed)
    players = [make_player(n, d, engine.cards, seed + k, plan, service) for k, (n, d) in enumerate(zip(names, decks))]
    on_start(game)
    started, moves, error, turn = time.time(), [], None, None
    try:
        while len(moves) < MAX_DECISIONS:
            if any(p is None for p in players):
                engine.run_pilots(game)
            view = engine.view(game, 0)
            if view["result"]:
                break
            seat = view["decision"]["player"]
            view = engine.view(game, seat)
            if view["turn"] != turn:
                turn = view["turn"]
                print(f"\n=== Turn {turn}: Player {view['cur'] + 1} ({names[view['cur']]}) ===")
            option, reason = players[seat].choose(view)
            label = board.option_text(view["decision"]["options"][option])
            print(f"P{seat + 1} {view['decision']['question']}: {label}" + (f"  // {reason}" if reason else ""))
            engine.answer(game, seat, option, view["t"])
            moves.append(option)
        else:
            error = f"stopped after {MAX_DECISIONS} decisions"
    except (ModelStopped, EngineError) as e:
        error = str(e)
    view = engine.view(game, 0)
    result = view["result"]
    winner = result["winner"] if result else None
    return {
        "id": f"{time.strftime('%Y%m%d-%H%M%S')}-{seed}",
        "seed": seed,
        "status": "finished" if result else "aborted",
        "winner_seat": winner,
        "winner": names[winner] if winner is not None else None,
        "reason": result["text"] if result else error,
        "turns": view["turn"],
        "seconds": round(time.time() - started, 1),
        "players": [
            {"seat": k, "player": names[k], "model": service.model_id(names[k]) if is_model(names[k]) else None,
             "provider": service.name if is_model(names[k]) else None,
             "deck": deck_names[k], "deck_hash": hashlib.sha256(decks[k].encode()).hexdigest()[:12],
             "prizes_left": view["players"][k]["prizes"], **(players[k].stats if players[k] else {})}
            for k in (0, 1)
        ],
        "turn_plans": plan,
        "engine": engine.version,
        "moves": moves,
    }


def replay(engine, record):
    """Plays a saved game again, move by move, and returns its number in the engine."""
    names = [p["player"] for p in record["players"]]
    decks = [read_deck(p["deck"]) for p in record["players"]]
    for deck, p in zip(decks, record["players"]):
        if hashlib.sha256(deck.encode()).hexdigest()[:12] != p["deck_hash"]:
            sys.exit(f"The deck list {p['deck']} has changed since this game, so it can't be replayed.")
    if engine.version != record["engine"]:
        print(f"Note: the game was played on engine {record['engine']}, this is {engine.version}.")
    pilots = [n if is_pilot(n) else "human" for n in names]
    game = engine.new_game(decks, pilots, record["seed"])
    for move in record["moves"]:
        if any(p != "human" for p in pilots):
            engine.run_pilots(game)
        view = engine.view(game, 0)
        engine.answer(game, view["decision"]["player"], move, view["t"])
    if any(p != "human" for p in pilots):
        engine.run_pilots(game)
    return game


def wait_to_close():
    if sys.stdin.isatty():
        input("\nThe game stays open in the browser. Press Enter to close it. ")


def main():
    p = argparse.ArgumentParser(description="Play Pokémon TCG games between two players.")
    p.add_argument("--a", default="haiku", help=f"{', '.join(MODELS['bedrock'])} or a full model ID (cost money); random, {', '.join(PILOTS)} (free)")
    p.add_argument("--b", default="haiku", help="the other player, same choices")
    p.add_argument("--deck-a", default="dragapult", help="a name in decks/ or a path to a .txt file")
    p.add_argument("--deck-b", default="lucario")
    p.add_argument("--provider", choices=list(KEYS), help="who runs the models and gets charged: Amazon Bedrock or the Claude Platform (default: the one whose API key is set)")
    p.add_argument("--games", type=int, default=1, help="the players swap seats after each game")
    p.add_argument("--seed", type=int, help="the same seed deals the same cards")
    p.add_argument("--no-plan", action="store_true", help="models skip the turn plan, which saves calls")
    p.add_argument("--open", action="store_true", help="open each game in the browser")
    p.add_argument("--results", type=Path, default=HERE / "results" / "games.jsonl")
    p.add_argument("--log-dir", type=Path, default=HERE / "logs")
    p.add_argument("--engine", help="folder of ptcg-engine (default: next to this project)")
    p.add_argument("--replay", metavar="ID", help="show a saved game again")
    args = p.parse_args()
    load_dotenv(HERE / ".env")

    with Engine(args.engine) as engine:
        if args.replay:
            records = [json.loads(line) for line in args.results.read_text(encoding="utf-8").splitlines()]
            record = next((r for r in records if r["id"] == args.replay), None)
            if not record:
                sys.exit(f"No game {args.replay} in {args.results}")
            link = engine.watch_link(replay(engine, record)) + "&t=0"
            print(f"{record['reason']}\nWatch it: {link}")
            webbrowser.open(link)
            return wait_to_close()

        models = [x for x in (args.a, args.b) if is_model(x)]
        service = choose_service(args.provider) if models else None
        if service:
            print(f"Models run on {TITLES[service.name]}, which charges that account: " + ", ".join(dict.fromkeys(map(service.model_id, models))))
        args.log_dir.mkdir(parents=True, exist_ok=True)
        args.results.parent.mkdir(parents=True, exist_ok=True)
        seed = args.seed if args.seed is not None else random.randrange(1, 10**9)

        def on_start(game):
            print(f"Watch it: {engine.watch_link(game)}")
            if args.open:
                webbrowser.open(engine.watch_link(game))

        failed = False
        for n in range(args.games):
            names, decks = [args.a, args.b], [args.deck_a, args.deck_b]
            if n % 2:
                names.reverse(), decks.reverse()
            safe = "-vs-".join(x.replace("/", "_").replace(":", "_") for x in names)
            log_path = args.log_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{safe}-{seed + n}.log"
            with open(log_path, "w", encoding="utf-8") as log, redirect_stdout(Tee(sys.stdout, log)):
                print(f"Game {n + 1} of {args.games}: Player 1 = {names[0]} ({decks[0]}), Player 2 = {names[1]} ({decks[1]}), seed {seed + n}")
                record = play_game(engine, names, decks, seed + n, not args.no_plan, service, on_start)
                record["log"] = log_path.name
                with open(args.results, "a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
                print(f"\n{record['status'].upper()}: {record['reason']}")
                for x in record["players"]:
                    extra = f", {x['calls']} calls, {x['fallbacks']} fallbacks" if "calls" in x else ""
                    print(f"  Player {x['seat'] + 1} = {x['player']} ({x['deck']}): {x['prizes_left']} Prize cards left{extra}")
                print(f"Saved as game {record['id']} in {args.results}")
            if record["status"] == "aborted":
                failed = True
                break
        wait_to_close()
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (EngineError, ServiceError) as e:
        sys.exit(str(e))
