"""The Elo table, and leagues on the real engine. Free players or a stand-in for the model, so nothing here costs money.

    uv run python -m unittest discover tests
"""
import io
import os
import random
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import league
import play
from engine import Engine
from ratings import ratings
from service import Service
from test_play import StandIn

HAIKU, OPUS = "claude-haiku-4-5", "claude-opus-4-5"


DECKS = ("top10/dragapult", "top10/slowking")


def game(a, b, winner, status="finished", model=False):
    """A saved game with `a` in seat 0. `winner` is a seat or None for a draw."""
    players = [{"seat": k, "player": n, "model": n if model else None, "deck": d, "deck_hash": d, "fallbacks": 0}
               for k, (n, d) in enumerate(zip((a, b), DECKS))]
    return {"status": status, "winner_seat": winner, "players": players, "engine": "e", "seed": 1}


def simulate(strengths, games, rng):
    """Games between random pairs, won with the chance that the Elo gap gives."""
    names, out = list(strengths), []
    for _ in range(games):
        a, b = rng.sample(names, 2)
        chance = 1 / (1 + 10 ** ((strengths[b] - strengths[a]) / 400))
        out.append(game(a, b, 0 if rng.random() < chance else 1))
    return out


class RatingsTest(unittest.TestCase):
    TRUE = {"a": 1700, "b": 1550, "c": 1450, "d": 1300}

    def test_the_order_and_the_gaps_come_back(self):
        rows = ratings(simulate(self.TRUE, 2000, random.Random(1)))
        self.assertEqual([r["name"] for r in rows], ["a", "b", "c", "d"])
        for r in rows:
            self.assertLess(abs(r["rating"] - self.TRUE[r["name"]]), 60)
        self.assertGreater(rows[0]["better"], 0.9)
        self.assertIsNone(rows[-1]["better"])

    def test_the_margins_cover_the_truth_about_95_percent_of_the_time(self):
        rng, inside, total = random.Random(2), 0, 0
        for _ in range(150):
            for r in ratings(simulate(self.TRUE, 250, rng)):
                inside += abs(r["rating"] - self.TRUE[r["name"]]) <= r["margin"]
                total += 1
        self.assertTrue(0.90 <= inside / total <= 0.99, inside / total)

    def test_a_player_who_never_lost_stays_finite(self):
        rows = ratings([game("a", "b", 0)] * 10)
        self.assertEqual((rows[0]["name"], rows[0]["wins"], rows[1]["losses"]), ("a", 10, 10))
        for r in rows:
            self.assertTrue(abs(r["rating"] - 1500) < 800 and 0 < r["margin"] < 800, r)

    def test_the_order_of_the_games_does_not_matter(self):
        records = simulate(self.TRUE, 300, random.Random(3))
        shuffled = records[::-1]
        random.Random(4).shuffle(shuffled)
        for x, y in zip(ratings(records), ratings(shuffled)):
            self.assertEqual(x["name"], y["name"])
            self.assertAlmostEqual(x["rating"], y["rating"], 6)
            self.assertAlmostEqual(x["margin"], y["margin"], 6)

    def test_draws_are_half_a_win_and_aborted_and_self_play_games_do_not_count(self):
        rows = ratings([game("a", "b", None), game("a", "b", 0, "aborted"), game("a", "a", 0), game("b", "b", None)])
        self.assertEqual([(r["wins"], r["losses"], r["draws"], r["games"]) for r in rows], [(0, 0, 1, 1)] * 2)
        self.assertAlmostEqual(rows[0]["rating"], rows[1]["rating"], 6)
        self.assertEqual(ratings([game("a", "a", 0)]), [])

    def test_a_model_is_named_by_its_model_id(self):
        rows = ratings([game("haiku", "sonnet", 0, model=True)])
        self.assertEqual({r["name"] for r in rows}, {"haiku", "sonnet"})
        record = game("haiku", "x", 0)
        record["players"][0]["model"] = HAIKU
        self.assertEqual({r["name"] for r in ratings([record])}, {HAIKU, "x"})


class Chooser(StandIn):
    """Brings the deck that `wanted` names, and plays as StandIn does."""

    def __init__(self, answers, wanted):
        super().__init__(answers)
        self.wanted, self.asked = wanted, []

    def create(self, **request):
        if request["tools"][0]["name"] != "choose_deck":
            return super().create(**request)
        text = request["messages"][0]["content"]
        self.asked.append(text)
        number = next((int(n) for n, title in re.findall(r"^DECK (\d+): (.+)$", text, re.M) if title == self.wanted), 99)
        usage = SimpleNamespace(input_tokens=1000, output_tokens=2, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name="choose_deck", input={"reason": "it is fast", "deck": number})], usage=usage)


class Failing(StandIn):
    def create(self, **request):
        raise anthropic.PermissionDeniedError("no access", response=httpx.Response(403, request=httpx.Request("POST", "http://test")), body=None)


class Heavy(StandIn):
    """Every answer uses a million input tokens."""

    def create(self, **request):
        answer = super().create(**request)
        answer.usage = SimpleNamespace(input_tokens=1_000_000, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return answer


class Checked(league.League):
    """Remembers what was promised at each start."""

    def reserve(self, estimate):
        why = super().reserve(estimate)
        if not why:
            self.promised = getattr(self, "promised", []) + [self.spent + self.reserved]
        return why


class LeagueTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.results = self.folder / "league.jsonl"

    def run_league(self, roster, kind=league.League, service=None, **options):
        self.league = kind(roster, self.results, self.folder, service, say=lambda *_: None, **options)
        with redirect_stdout(io.StringIO()):
            return self.league.run()

    def saved(self):
        return league.read(self.results)

    def test_free_players_play_both_games_of_each_match_with_swapped_seats_on_one_seed(self):
        self.assertIsNone(self.run_league(["rules", "random", "search"], games=6, parallel=3))
        records = self.saved()
        self.assertEqual(len(records), 6)
        matches = {}
        for r in records:
            matches.setdefault(r["match"], {})[r["game"]] = r
        self.assertEqual(len(matches), 3)
        for m in matches.values():
            one, two = m[1], m[2]
            self.assertEqual(one["seed"], two["seed"])
            self.assertEqual([p["player"] for p in one["players"]], [p["player"] for p in two["players"]][::-1])
            self.assertEqual([p["deck"] for p in one["players"]], [p["deck"] for p in two["players"]][::-1])
            self.assertEqual(one["prompt_hash"], league.PROMPT_HASH)
            self.assertNotEqual(one["players"][0]["player"], one["players"][1]["player"])
        met = sorted(tuple(sorted(p["player"] for p in m[1]["players"])) for m in matches.values())
        self.assertEqual(met, [("random", "rules"), ("random", "search"), ("rules", "search")])
        self.assertTrue((self.folder / records[0]["log"]).read_text().startswith("Match "))

    def test_a_run_that_stopped_after_one_game_finishes_that_match_first(self):
        self.run_league(["rules", "random", "search"], games=1)
        (first,) = self.saved()
        self.run_league(["rules", "random", "search"], games=1)
        records = self.saved()
        self.assertEqual(len(records), 2)
        second = records[1]
        self.assertEqual((second["match"], second["game"], second["seed"]), (first["match"], 2, first["seed"]))
        self.assertEqual([(p["player"], p["deck"]) for p in second["players"]], [(p["player"], p["deck"]) for p in first["players"]][::-1])

    def test_a_model_plays_both_games_with_the_deck_it_chose(self):
        r = random.Random(6)
        client = Chooser(lambda _, n: r.randrange(n), "slowking")
        self.assertIsNone(self.run_league([HAIKU, OPUS], service=Service("claude", client), budget=100, games=2))
        records = self.saved()
        self.assertEqual([p["deck"] for x in records for p in x["players"]], ["top10/slowking"] * 4)
        self.assertEqual([p.get("deck_reason") for x in records for p in x["players"]], ["it is fast"] * 2 + [None] * 2)
        self.assertEqual(len(client.asked), 2)  # once for each player, not for each game
        for text in client.asked:
            self.assertEqual(len(re.findall(r"^DECK \d+: ", text, re.M)), 10)
            self.assertNotIn("players at", text)  # how popular a deck is stays unsaid
        self.assertEqual(sum(p["calls"] for x in records for p in x["players"]), len(client.requests) + 2)

    def test_a_model_that_names_no_deck_gets_one_and_that_is_counted(self):
        r = random.Random(7)
        self.run_league([HAIKU, "random"], service=Service("claude", Chooser(lambda _, n: r.randrange(n), "nothing")), budget=100, games=1)
        me = next(p for p in self.saved()[0]["players"] if p["model"])
        self.assertIn(Path(me["deck"]).stem, league.POOL)
        self.assertEqual((me["bad_answers"], me["fallbacks"]), (3, 1))

    def test_a_model_that_can_not_choose_stops_the_league(self):
        reason = self.run_league([HAIKU, OPUS], service=Service("claude", Failing(None)), budget=100)
        self.assertIn("no access", reason)
        self.assertEqual(self.saved(), [])

    def test_every_deck_in_the_pool_is_legal(self):
        self.assertEqual(len(league.POOL), 10)
        with Engine() as engine:
            for text in league.POOL.values():
                engine.new_game([text, text], ["human", "human"], 1)

    def test_all_models_play_about_equally_often(self):
        rng = random.Random(8)
        test = league.League(list(league.PRICES), self.results, self.folder)
        test.random = random.Random(9)
        running = {}
        for _ in range(40):
            while len(running) < 4:
                m = test.next_match(running)
                running[m.id] = m
            m = running.pop(rng.choice(list(running)))
            test.records += [game(*names, 0, model=True) | {"match": m.id, "game": n} for n, names in ((1, (m.a, m.b)), (2, (m.b, m.a)))]
        matches = Counter(p["model"] for r in test.records if r["game"] == 1 for p in r["players"])
        matches.update(p for m in running.values() for p in (m.a, m.b))
        self.assertLessEqual(max(matches.values()) - min(matches[m] for m in league.PRICES), 3)

    def test_ctrl_c_lets_running_games_finish(self):
        # A new session stands for a terminal: the signal reaches the league and its engines.
        code = "import signal, league; signal.signal(signal.SIGINT, signal.default_int_handler); league.main()"
        shown = self.folder / "shown.txt"
        with open(shown, "w", encoding="utf-8") as out:
            run = subprocess.Popen([sys.executable, "-u", "-c", code, "--play", "--players", "search,rules", "--games", "40", "--parallel", "2",
                                    "--results", str(self.results), "--log-dir", str(self.folder)],
                                   cwd=league.HERE, start_new_session=True, stdout=out, stderr=subprocess.STDOUT)
        end = time.time() + 30
        while "Match m" not in shown.read_text(encoding="utf-8") and time.time() < end:
            time.sleep(0.05)
        time.sleep(0.5)
        os.killpg(run.pid, signal.SIGINT)
        run.wait(timeout=60)
        output = shown.read_text(encoding="utf-8")
        self.assertIn("Match m", output)
        self.assertEqual(run.returncode, 0, output)
        self.assertEqual(len(self.saved()), output.count("Match m"))
        self.assertLess(len(self.saved()), 40)

    def crafted(self, tokens):
        """The first game of a match between two models, which cost `tokens` input tokens each."""
        record = game(HAIKU, OPUS, 0, model=True)
        for p in record["players"]:
            p |= {"input_tokens": tokens, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}
        record |= {"match": "m7", "game": 1, "seed": 7}
        play.save(record, self.results)

    def test_a_game_that_does_not_fit_the_budget_is_not_started(self):
        self.crafted(1_000_000)  # costs 1 + 5 dollars, so the missing game is estimated at 6
        client = Heavy(lambda _, n: 0)
        self.run_league([HAIKU, OPUS], Checked, Service("claude", client), budget=5.9)
        self.assertEqual((client.requests, len(self.saved())), ([], 1))

    def test_a_game_that_fits_starts_and_nothing_starts_after_it_went_over(self):
        self.crafted(1_000_000)
        r = random.Random(5)
        client = Heavy(lambda _, n: r.randrange(n))
        self.run_league([HAIKU, OPUS], Checked, Service("claude", client), budget=6.5, parallel=1)
        records = self.saved()
        self.assertEqual([(x["match"], x["game"]) for x in records], [("m7", 1), ("m7", 2)])
        self.assertTrue(all(promised <= 6.5 for promised in self.league.promised))
        self.assertGreater(self.league.spent, 6.5)  # a running game may cost more than its estimate

    def test_an_aborted_game_stops_the_league_and_is_saved_with_its_cost(self):
        self.crafted(0)  # its players have their decks, so the next game is the first call
        reason = self.run_league([HAIKU, OPUS], Checked, Service("claude", Failing(None)), budget=100)
        self.assertIn("no access", reason)
        records = self.saved()
        self.assertEqual([(r["status"], r["match"]) for r in records], [("finished", "m7"), ("aborted", "m7")])

    def test_the_report_warns_when_setups_are_mixed(self):
        records = [game("a", "b", 0), game("b", "a", 1)]
        records[1]["engine"] = "other"
        out = io.StringIO()
        league.report(records, lambda text: print(text, file=out))
        self.assertIn("WARNING", out.getvalue())
        out = io.StringIO()
        league.report(records[:1], lambda text: print(text, file=out))
        self.assertNotIn("WARNING", out.getvalue())
        self.assertRegex(out.getvalue(), r"dragapult +won +1 of +1 games")


if __name__ == "__main__":
    unittest.main()
