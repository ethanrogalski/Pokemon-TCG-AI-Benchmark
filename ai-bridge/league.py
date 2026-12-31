"""Ranks players by Elo. For each match they bring a deck of their choice from decks/top10, as at a tournament.

    uv run python league.py                                        # the table from results/league.jsonl
    uv run python league.py --play --budget 20 --games 40          # costs money, up to about 20 dollars
    uv run python league.py --play --players rules,random,search --games 12   # free
    uv run python league.py --dry-run                              # the next pairings and what they should cost
"""
import argparse
import hashlib
import json
import random
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from dotenv import load_dotenv

import play
from engine import DECKS, Engine
from models import MODELS, PRICES
from players import DECK_RULES, RULES, ModelStopped, choose_deck
from ratings import name_of, ratings
from service import KEYS, TITLES, ServiceError, choose_service

HERE = Path(__file__).resolve().parent
POOL = {f.stem: f.read_text(encoding="utf-8") for f in sorted((DECKS / "top10").glob("*.txt"))}  # the decks to choose from
POOL_HASH = hashlib.sha256(json.dumps(POOL).encode()).hexdigest()[:12]
PROMPT_HASH = hashlib.sha256((RULES + DECK_RULES).encode()).hexdigest()[:12]
# Tokens per game of a model that has not played yet: input, output, cache read, cache write. Means of the first two games,
# between the Haiku models. The output is that of Haiku 5.5, which was the only one that thought.
UNSEEN = (160000, 67000, 320000, 4000)
NO_PRICE = "has no price in models.PRICES, so its cost can't be counted"


class Match(NamedTuple):
    id: str
    seed: int
    a: str  # sits in seat 0 in game 1, in seat 1 in game 2
    b: str
    games: tuple  # the games still to play: 1 and 2, or the one that is missing
    decks: dict = None  # player to deck, once they have chosen


def cost(player):
    """Dollars for the tokens of one player in one record."""
    price = PRICES.get(player.get("model"))
    tokens = [player.get(k, 0) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")]
    return sum(t * c for t, c in zip(tokens, price)) / 1e6 if price else 0.0


def per_model(records):
    """Model ID to [dollars, games] over all records, aborted ones too."""
    out = {}
    for r in records:
        for p in r["players"]:
            if p.get("model"):
                total = out.setdefault(p["model"], [0.0, 0])
                total[0] += cost(p)
                total[1] += 1
    return out


def group(records):
    """Match id to its players, seed and finished games."""
    out = {}
    for r in records:
        if "match" in r:
            x, y = map(name_of, r["players"])
            a, b = (x, y) if r["game"] == 1 else (y, x)
            m = out.setdefault(r["match"], {"seed": r["seed"], "a": a, "b": b, "done": set(),
                                           "decks": {name_of(p): Path(p["deck"]).stem for p in r["players"]}})
            if r["status"] == "finished":
                m["done"].add(r["game"])
    return out


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class League:
    """Plays matches in threads and keeps the books. All of its state comes from the results file, so a run can be resumed."""

    def __init__(self, roster, results, log_dir, service=None, budget=None, games=None, parallel=4, engine=None, say=print):
        self.roster, self.results, self.log_dir, self.service = roster, results, log_dir, service
        self.budget = float("inf") if budget is None else budget
        self.max_games, self.parallel, self.engine_dir, self.tell = games, parallel, engine, say
        self.records = read(results)
        self.running = {}  # match id to Match
        self.engines = []
        self.spent = self.reserved = 0.0  # dollars this run: spent, and promised to games that are running
        self.started = 0
        self.stopped = False
        self.failed = None  # why the league stopped, if it had to
        self.random = random.Random()
        self.cond = threading.Condition()

    def guess(self, name):
        """Dollars a game of this player will cost: its mean so far, or what the usual tokens cost."""
        if not play.is_model(name):
            return 0.0
        total, n = per_model(self.records).get(name, (0, 0))
        if n:
            return total / n
        return sum(t * c for t, c in zip(UNSEEN, PRICES[name])) / 1e6

    def next_match(self, running=None):
        """A match with one game missing, or a new one between the player with the fewest matches and one it has met least.

        Among those the one with the fewest matches comes first, then the one with the nearest rating."""
        running = self.running if running is None else running
        groups = group(self.records)
        busy = {p for m in running.values() for p in (m.a, m.b)}
        missing = [(i, g) for i, g in groups.items() if len(g["done"]) == 1 and i not in running and g["a"] in self.roster and g["b"] in self.roster]
        if missing:
            i, g = min(missing, key=lambda x: len({x[1]["a"], x[1]["b"]} & busy))
            return Match(i, g["seed"], g["a"], g["b"], (3 - next(iter(g["done"])),), g["decks"])
        counts, met = Counter({p: 0 for p in self.roster}), Counter()
        for a, b in [(g["a"], g["b"]) for g in groups.values() if g["done"]] + [(m.a, m.b) for m in running.values()]:
            if a in counts and b in counts:
                counts[a] += 1
                counts[b] += 1
                met[frozenset((a, b))] += 1
        rating = {row["name"]: row["rating"] for row in ratings(self.records)}
        free = [p for p in self.roster if p not in busy] or self.roster
        first = min(free, key=lambda p: (counts[p], self.random.random()))
        others = [p for p in self.roster if p != first]
        others = [p for p in others if p not in busy] or others
        second = min(others, key=lambda p: (met[frozenset((first, p))], counts[p], abs(rating.get(p, 1500) - rating.get(first, 1500)), self.random.random()))
        seed = self.random.randrange(1, 10**9)
        return Match(f"m{seed}", seed, first, second, (1, 2))

    def reserve(self, estimate):
        """Takes the estimate from the budget for a game that is about to start. Returns why it can't, or None."""
        with self.cond:
            if self.stopped:
                return "stopped"
            if self.spent + self.reserved + estimate > self.budget:
                return "budget"
            self.reserved += estimate

    def halt(self, why):
        with self.cond:
            self.failed = self.failed or why
            self.stopped = True
            self.cond.notify_all()

    def run(self):
        """Plays until the games, the budget or the pairings are used up, or a game fails. Returns why it failed, if it did."""
        with Engine(self.engine_dir) as engine:
            self.cards = engine.cards
        threads = []
        try:
            while True:
                with self.cond:
                    while len(self.running) >= self.parallel and not self.stopped:
                        self.cond.wait()
                    match = self.next_match()
                    estimate = sum(map(self.guess, (match.a, match.b)))
                    why = "games" if self.max_games is not None and self.started >= self.max_games else self.reserve(estimate)
                    if why == "budget" and self.running:
                        self.cond.wait()
                        continue
                    if why:
                        if why == "budget":
                            self.tell(f"Budget used up: ${self.spent:.2f} of ${self.budget:.2f}.")
                        break
                    if self.max_games is not None:
                        match = match._replace(games=match.games[:self.max_games - self.started])
                    self.started += len(match.games)  # the whole match counts, so no other match takes its second game
                    self.running[match.id] = match
                threads.append(threading.Thread(target=self.play_match, args=(match, estimate), daemon=True))
                threads[-1].start()
        except KeyboardInterrupt:
            self.stopped = True
            self.tell("Stopping. Games that are running will finish and be saved. Press Ctrl+C again to give them up.")
        try:
            for t in threads:
                t.join()
        except KeyboardInterrupt:
            for engine in list(self.engines):
                engine.__exit__()
        return self.failed

    def bring(self, name):
        """The deck that a player brings to a match, why, and the tokens it took. Free players bring any."""
        if not play.is_model(name):
            return self.random.choice(sorted(POOL)), "", {}
        return choose_deck(self.service.client, self.service.model_id(name), POOL, self.cards, self.random)

    def play_match(self, match, estimate):
        try:
            chosen = {}
            if not match.decks:
                try:
                    for name in (match.a, match.b):
                        chosen[name] = self.bring(name)
                        self.tell(f"{name} brings {chosen[name][0]} to {match.id}" + (f": {chosen[name][1]}" if chosen[name][1] else ""))
                except ModelStopped as e:
                    return self.halt(f"{name} could not choose a deck: {e}")
                match = match._replace(decks={name: c[0] for name, c in chosen.items()})
            for number in match.games:
                if number != match.games[0]:
                    estimate = self.guess(match.b) + self.guess(match.a)
                    if self.reserve(estimate):
                        return
                self.play_game(match, number, estimate, chosen if number == match.games[0] else {})
                if self.stopped:
                    return
        except Exception as e:  # the league can't go on, and the others should not start new games
            self.halt(f"{type(e).__name__}: {e}")
        finally:
            with self.cond:
                del self.running[match.id]
                self.cond.notify_all()

    def play_game(self, match, number, estimate, chosen):
        """`chosen` is what the players said when they chose their decks. It is saved, and paid for, with this game."""
        names = [match.a, match.b][::1 if number == 1 else -1]
        safe = "-vs-".join(x.replace("/", "_").replace(":", "_") for x in names)
        path = self.log_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{match.id}-{number}-{safe}.log"
        title = f"Match {match.id}, game {number}: Player 1 = {names[0]} ({match.decks[names[0]]}), Player 2 = {names[1]} ({match.decks[names[1]]}), seed {match.seed}"
        self.tell(title)
        record = None
        try:
            with open(path, "w", encoding="utf-8", buffering=1) as log, Engine(self.engine_dir) as engine:
                self.engines.append(engine)
                try:
                    print(title, file=log)
                    record = play.play_game(engine, names, [f"top10/{match.decks[n]}" for n in names], match.seed, True, self.service, say=lambda text: print(text, file=log))
                finally:
                    self.engines.remove(engine)
            record |= {"match": match.id, "game": number, "prompt_hash": PROMPT_HASH, "pool_hash": POOL_HASH, "log": path.name}
            for name, p in zip(names, record["players"]):
                if name in chosen:
                    p["deck_reason"] = chosen[name][1]
                    p |= {k: p[k] + n for k, n in chosen[name][2].items()}
            play.save(record, self.results)
        finally:
            with self.cond:
                self.reserved -= estimate
                if record:
                    self.records.append(record)
                    self.spent += sum(map(cost, record["players"]))
                    if record["status"] == "aborted":
                        self.halt(f"{names[0]} against {names[1]}: {record['reason']}")
        paid = sum(map(cost, record["players"]))
        self.tell(f"{record['status'].upper()} {match.id} game {number}: {record['winner'] or record['reason']}, "
                  f"{record['turns']} turns, ${paid:.2f}. Spent ${self.spent:.2f}" + (f" of ${self.budget:.2f}" if self.budget != float("inf") else ""))


def report(records, say=print):
    rows = ratings(records)
    if rows:
        say(f"{'':3}{'player':32}{'rating':>7}{'95%':>6}{'W':>5}{'L':>4}{'D':>4}{'games':>6}  stronger than next")
        for k, r in enumerate(rows, 1):
            chance = "" if r["better"] is None else f"{r['better']:.0%}"
            say(f"{k:>2} {r['name']:32}{r['rating']:7.0f}{'±' + format(r['margin'], '.0f'):>6}{r['wins']:5}{r['losses']:4}{r['draws']:4}{r['games']:6}  {chance}")
        say("± is the 95% margin of the rating. The last column is the chance of being truly stronger than the next player.")
    else:
        say("No finished games between two different players yet.")
    brought, played, won = {}, Counter(), Counter()
    for g in group(records).values():
        for name, deck in g["decks"].items():
            brought.setdefault(name, Counter())[deck] += bool(g["done"])
    for r in records:
        decks = [Path(p["deck"]).stem for p in r["players"]]
        if r["status"] == "finished" and decks[0] != decks[1]:
            played.update(decks)
            if r["winner_seat"] is not None:
                won[decks[r["winner_seat"]]] += 1
    if played:
        say("\nDecks, without games against the same deck:")
        for d in sorted(played, key=lambda d: -won[d] / played[d]):
            say(f"  {d:32}won {won[d]:3} of {played[d]:3} games ({won[d] / played[d]:.0%})")
    if brought:
        say("\nDecks brought, by matches:")
        for row in rows:
            say(f"  {row['name']:32}" + ", ".join(f"{d} {n}" for d, n in (+brought.get(row["name"], Counter())).most_common()))
    money = per_model(records)
    if money:
        say("\nDollars per game: " + ", ".join(f"{m} ${t / n:.2f} ({n} games)" for m, (t, n) in sorted(money.items())))
    fallbacks = Counter()
    for r in records:
        for p in r["players"]:
            fallbacks[p.get("model") or p["player"]] += p.get("fallbacks", 0)
    if +fallbacks:
        say("Fallbacks (no valid answer): " + ", ".join(f"{m} {n}" for m, n in (+fallbacks).most_common()))
    cut = Counter()
    for r in records:
        for p in r["players"]:
            cut[name_of(p)] += p.get("cut_turns", 0)
    if +cut:
        say(f"Turns ended after {play.TURN_LIMIT} decisions: " + ", ".join(f"{m} {n}" for m, n in (+cut).most_common()))
    aborted = sum(r["status"] == "aborted" for r in records)
    if aborted:
        say(f"Aborted games (a model service failed, not counted in the table): {aborted}")
    setups = Counter((r["engine"], r.get("pool_hash"), r.get("prompt_hash")) for r in records)
    if len(setups) > 1:
        say(f"\nWARNING: this file mixes {len(setups)} setups (engine, decks, prompt), so the table compares games that are not alike:")
        for (engine, pool, prompt), n in setups.most_common():
            say(f"  {n} games: engine {engine}, decks {pool}, prompt {prompt}")


def main():
    p = argparse.ArgumentParser(description="Elo ratings from matches. A match is two games between the same two players on the same seed, "
                                "with the seats swapped. Before it each player chooses one of the decks in decks/top10 and keeps it for both games.")
    p.add_argument("--play", action="store_true", help="play games, then show the table. Without it the table is shown from the results file")
    p.add_argument("--budget", type=float, metavar="DOLLARS", help="most dollars to spend this run. Required with paid models. "
                   "A game starts only if its estimate fits, but running games can go over their estimate")
    p.add_argument("--players", help="comma separated: models by short name or full ID, and random, rules, search, search-strong (default: every model in models.PRICES)")
    p.add_argument("--games", type=int, help="most games to start this run")
    p.add_argument("--parallel", type=int, default=4, help="matches that run at the same time")
    p.add_argument("--results", type=Path, default=HERE / "results" / "league.jsonl")
    p.add_argument("--log-dir", type=Path, default=HERE / "logs")
    p.add_argument("--dry-run", action="store_true", help="show the next pairings and what they should cost, and start nothing")
    p.add_argument("--provider", choices=list(KEYS), default="claude", help="who runs the models and gets charged")
    args = p.parse_args()

    if not (args.play or args.dry_run):
        return report(read(args.results))
    roster = [MODELS[args.provider].get(x, x) if play.is_model(x) else x for x in (args.players.split(",") if args.players else PRICES)]
    if len(set(roster)) < 2 or play.PERSON in roster:
        p.error("--players needs at least two different players, and no human")
    paid = [x for x in roster if play.is_model(x)]
    if unpriced := [x for x in paid if x not in PRICES]:
        p.error(f"{', '.join(unpriced)} {NO_PRICE}")
    if args.play and not args.dry_run and paid and args.budget is None:
        p.error("--budget is needed when a player is a paid model")
    if args.play and args.games is None and args.budget is None:
        p.error("give --games or --budget, or the league would never end")

    service = None
    if paid and not args.dry_run:
        load_dotenv(HERE / ".env")
        service = choose_service(args.provider)
        print(f"Models run on {TITLES[service.name]}, which charges that account: {', '.join(paid)}")
    args.log_dir.mkdir(parents=True, exist_ok=True)
    args.results.parent.mkdir(parents=True, exist_ok=True)
    league = League(roster, args.results, args.log_dir, service, args.budget, args.games, args.parallel)
    if args.dry_run:
        running, total = {}, 0.0
        for _ in range(args.parallel):
            m = league.next_match(running)
            running[m.id] = m
            games = f"game {m.games[0]} only, as the match is half played" if len(m.games) == 1 else "both games"
            estimate = sum(map(league.guess, (m.a, m.b))) * len(m.games)
            total += estimate
            print(f"{m.a} (seat 1 in game 1) against {m.b}, seed {m.seed}, {games}: about ${estimate:.2f}")
        print(f"About ${total:.2f} for these {len(running)} matches. Games that are running can cost more than their estimate.")
        return
    reason = league.run()
    report(league.records)
    if reason:
        sys.exit(f"STOPPED, nothing new was started: {reason}")


if __name__ == "__main__":
    try:
        main()
    except (play.EngineError, ServiceError) as e:
        sys.exit(str(e))
