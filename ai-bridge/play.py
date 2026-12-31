"""Plays games between two players and saves every result.

    uv run python play.py --a haiku --b haiku            # two models, costs money
    uv run python play.py --a random --b rules           # free
    uv run python play.py --ui                           # choose the players in the page
    uv run python play.py --replay <game id from results/games.jsonl>
"""
import argparse
import hashlib
import json
import random
import sys
import threading
import time
import webbrowser
from contextlib import redirect_stdout, suppress
from pathlib import Path

from dotenv import load_dotenv

import board
from engine import Engine, EngineError
from models import MODELS
from players import ModelPlayer, ModelStopped, RandomPlayer, safe
from service import KEYS, TITLES, ServiceError, choose_service

HERE = Path(__file__).resolve().parent
PILOTS = ("rules", "search", "search-strong")  # played by the engine itself, free
PERSON = "human"  # someone who plays in the page
MAX_DECISIONS = 3000
TURN_LIMIT = 60  # decisions. Some Abilities have no limit, and each use would be a paid call. Normal turns stay below 25
SAVING = threading.Lock()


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


def make_player(name, deck, cards, seed, plan, service, say):
    if name == "random":
        return RandomPlayer(seed)
    return ModelPlayer(service.client, service.model_id(name), board.parse_deck(deck, cards), cards, plan, say)


def play_game(engine, names, deck_names, seed, plan, service=None, on_start=lambda game: None, say=print):
    """One game. `names` and `deck_names` go by seat. Returns the record that is saved."""
    decks = [read_deck(d) for d in deck_names]
    game = engine.new_game(decks, ["human" if not is_pilot(n) else n for n in names], seed)
    on_start(game)
    return run_game(engine, game, names, [is_pilot(n) for n in names], deck_names, decks, seed, plan, service, say)


def wait_for_person(engine, game, seat, position):
    """Waits until the person at `seat` has answered in the page. Returns the option and its line in the log."""
    while (view := engine.view(game, seat))["len"] - 1 == position:
        if view["stopped"]:
            raise EngineError(f"the game was stopped: {view['stopped']}")
        time.sleep(0.5)
    return engine.view(game, seat, position)["decision"]["chosen"], view["log"][position]["text"]


def run_game(engine, game, names, by_engine, deck_names, decks, seed, plan, service, say=print):
    """Plays a game that the engine has dealt. `by_engine` tells which seats the engine plays itself."""
    players = [None if by_engine[k] or names[k] == PERSON else make_player(names[k], decks[k], engine.cards, seed + k, plan, service, say)
               for k in (0, 1)]
    started, moves, error, turn, taken, cut = time.time(), [], None, None, 0, (set(), set())
    try:
        while len(moves) < MAX_DECISIONS:
            if any(by_engine):
                engine.run_pilots(game)
            view = engine.view(game, 0)
            if view["result"]:
                break
            seat = view["decision"]["player"]
            view = engine.view(game, seat)
            if view["turn"] != turn:
                turn, taken = view["turn"], 0
                say(f"\n=== Turn {turn}: Player {view['cur'] + 1} ({names[view['cur']]}) ===")
            if names[seat] == PERSON:
                option, text = wait_for_person(engine, game, seat, view["t"])
                say(f"P{seat + 1} {text}")
                moves.append(option)
                continue
            taken += 1
            if taken > TURN_LIMIT:
                option, reason = safe(view["decision"]["options"]), f"TURN LIMIT: more than {TURN_LIMIT} decisions"
                cut[seat].add(turn)
            else:
                option, reason = players[seat].choose(view)
            label = board.option_text(view["decision"]["options"][option])
            say(f"P{seat + 1} {view['decision']['question']}: {label}" + (f"  // {reason}" if reason else ""))
            engine.answer(game, seat, option, view["t"])
            moves.append(option)
        else:
            error = f"stopped after {MAX_DECISIONS} decisions"
    except (ModelStopped, EngineError) as e:
        error = str(e)
    view = engine.view(game, 0)
    result = view["result"]
    winner = result["winner"] if result else None
    models = [not by_engine[k] and is_model(names[k]) for k in (0, 1)]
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
            {"seat": k, "player": names[k], "model": service.model_id(names[k]) if models[k] else None,
             "provider": service.name if models[k] else None, "by_engine": by_engine[k],
             "deck": deck_names[k], "deck_hash": hashlib.sha256(decks[k].encode()).hexdigest()[:12],
             "prizes_left": view["players"][k]["prizes"], "cut_turns": len(cut[k]), **(players[k].stats if players[k] else {})}
            for k in (0, 1)
        ],
        "turn_plans": plan,
        "engine": engine.version,
        "moves": moves,
    }


class PageGames:
    """Plays the models' seats in games that are started with "New game" in the page. Each game has its own thread."""

    def __init__(self, engine, service, note, plan, results, log_dir):
        self._engine, self._service, self._plan = engine, service, plan
        self._results, self._log_dir = results, log_dir
        self._seen = set()
        names = MODELS[service.name] if service else {}
        engine.offer_models(names, note)
        threading.Thread(target=self._look, daemon=True).start()

    def _look(self):
        try:
            while True:
                for game in self._engine.model_games():
                    if game["id"] not in self._seen:
                        self._seen.add(game["id"])
                        threading.Thread(target=self._play, args=(game,), daemon=True).start()
                time.sleep(0.5)
        except (EngineError, OSError):
            pass  # the engine has closed

    def _play(self, game):
        names, seed = game["pilots"], int(game["seed"])
        # The engine has its own "random", so here only people and models are left to others.
        by_engine = [n == "random" or is_pilot(n) for n in names]
        path = self._log_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{'-vs-'.join(names)}-{seed}.log"
        title = f"Game {game['id']} from the page: Player 1 = {names[0]} ({game['decks'][0]}), Player 2 = {names[1]} ({game['decks'][1]}), seed {seed}"
        with open(path, "w", encoding="utf-8", buffering=1) as log:
            def say(text):
                print(text, file=log)

            def tell(text):
                say(text)
                print(text, file=sys.__stdout__, flush=True)
            tell(title)
            try:
                record = run_game(self._engine, game["id"], names, by_engine, game["decks"], game["lists"], seed, self._plan, self._service, say)
                for player, deck in zip(record["players"], game["lists"]):
                    player["deck_list"] = deck  # it may be pasted or one of the engine's own
                record["log"] = path.name
                save(record, self._results)
                tell(f"\n{record['status'].upper()}: {record['reason']}\nSaved as game {record['id']}, log in {path}")
                why = record["reason"] if record["status"] == "aborted" else None
            except Exception as e:  # the page must not wait for a model that will never answer
                why = f"{type(e).__name__}: {e}"
                tell(f"Game {game['id']} broke off: {why}")
            if why:
                with suppress(EngineError, OSError):
                    self._engine.stop(game["id"], why)


def save(record, results):
    with SAVING, open(results, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def replay(engine, record):
    """Plays a saved game again, move by move, and returns its number in the engine."""
    decks = [p.get("deck_list") or read_deck(p["deck"]) for p in record["players"]]
    for deck, p in zip(decks, record["players"]):
        if hashlib.sha256(deck.encode()).hexdigest()[:12] != p["deck_hash"]:
            sys.exit(f"The deck list {p['deck']} has changed since this game, so it can't be replayed.")
    if engine.version != record["engine"]:
        print(f"Note: the game was played on engine {record['engine']}, this is {engine.version}.")
    pilots = [p["player"] if p.get("by_engine", is_pilot(p["player"])) else "human" for p in record["players"]]
    game = engine.new_game(decks, pilots, record["seed"])
    for move in record["moves"]:
        if any(p != "human" for p in pilots):
            engine.run_pilots(game)
        view = engine.view(game, 0)
        engine.answer(game, view["decision"]["player"], move, view["t"])
    if any(p != "human" for p in pilots):
        engine.run_pilots(game)
    return game


def wait_to_close(text="The game stays open in the browser."):
    if sys.stdin.isatty():
        input(f"\n{text} Press Enter to close the engine, which also ends games started in the page. ")


def main():
    p = argparse.ArgumentParser(description="Play Pokémon TCG games between two players.")
    p.add_argument("--a", default="haiku", help=f"{', '.join(MODELS['bedrock'])} or a full model ID (cost money); random, {', '.join(PILOTS)} (free)")
    p.add_argument("--b", default="haiku", help="the other player, same choices")
    p.add_argument("--deck-a", default="dragapult", help="a name in decks/ or a path to a .txt file")
    p.add_argument("--deck-b", default="lucario")
    p.add_argument("--provider", choices=list(KEYS), help="who runs the models and gets charged: Amazon Bedrock or the Claude Platform (default: the one whose API key is set)")
    p.add_argument("--ui", action="store_true", help="only open the page. Its 'New game' button starts the games, with models too")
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

        args.log_dir.mkdir(parents=True, exist_ok=True)
        args.results.parent.mkdir(parents=True, exist_ok=True)
        try:
            page_service = choose_service(args.provider)
            note = f"Models run on {TITLES[page_service.name]}, which charges your account for every game."
        except ServiceError as e:
            page_service, note = None, f"No models: {e}"
        PageGames(engine, page_service, note, not args.no_plan, args.results, args.log_dir)
        if args.ui:
            print(f"{note}\nOpen {engine.page_link()} and press 'New game'.")
            webbrowser.open(engine.page_link())
            return wait_to_close("The page is open in the browser.")

        models = [x for x in (args.a, args.b) if is_model(x)]
        service = choose_service(args.provider) if models else None
        if service:
            print(f"Models run on {TITLES[service.name]}, which charges that account: " + ", ".join(dict.fromkeys(map(service.model_id, models))))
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
                save(record, args.results)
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
