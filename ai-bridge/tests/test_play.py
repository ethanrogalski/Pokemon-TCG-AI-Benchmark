"""Whole games on the real engine. The model is replaced by a stand-in, so nothing here costs money.

    uv run python -m unittest discover tests
"""
import io
import json
import os
import random
import re
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import board
import play
from engine import Engine
from models import MODELS, PRICES
from players import thinking
from service import Service, ServiceError, choose_service

DECKS = ["dragapult", "lucario"]


class StandIn:
    """Answers like the Anthropic client. `answers(n, options)` gives the option for call n."""

    def __init__(self, answers):
        self.messages = self
        self.requests = []
        self._answers = answers

    def create(self, **request):
        self.requests.append(request)
        name, = (t["name"] for t in request["tools"])
        if name == "plan_turn":
            given = {"situation": "even", "steps": ["attach", "attack"]}
        else:
            numbers = re.findall(r"^  (\d+): ", request["messages"][0]["content"].split("OPTIONS:")[-1], re.M)
            given = {"reason": "because", "option": self._answers(len(self.requests), len(numbers))}
        usage = SimpleNamespace(input_tokens=10, output_tokens=2, cache_read_input_tokens=5, cache_creation_input_tokens=0)
        return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name=name, input=given)], usage=usage)


class PlayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine()

    @classmethod
    def tearDownClass(cls):
        cls.engine.__exit__()

    def game(self, names, client=None, seed=5, plan=True):
        with redirect_stdout(io.StringIO()):
            return play.play_game(self.engine, names, DECKS, seed, plan, client and Service("bedrock", client))

    def test_models_play_a_whole_game(self):
        r = random.Random(1)
        client = StandIn(lambda _, n: r.randrange(n))
        record = self.game(["haiku", "sonnet"], client)
        self.assertEqual(record["status"], "finished", record["reason"])
        self.assertEqual([p["fallbacks"] for p in record["players"]], [0, 0])
        self.assertEqual({q["model"] for q in client.requests}, {p["model"] for p in record["players"]})
        self.assertEqual(sum(p["calls"] for p in record["players"]), len(client.requests))

    def test_each_model_sees_only_its_own_cards(self):
        r = random.Random(2)
        client = StandIn(lambda _, n: r.randrange(n))
        self.game(["haiku", "sonnet"], client)
        for q in client.requests:
            own, foe = ("Dragapult ex", "Mega Lucario ex") if "haiku" in q["model"] else ("Mega Lucario ex", "Dragapult ex")
            self.assertIn(own, q["system"][0]["text"])
            self.assertNotIn(foe, q["system"][0]["text"])

    def test_bad_answers_end_in_a_safe_choice(self):
        for bad in (99, -1, None, "2", True):
            record = self.game(["haiku", "random"], StandIn(lambda *_: bad))
            self.assertEqual(record["status"], "finished", record["reason"])
            me = record["players"][0]
            self.assertGreater(me["fallbacks"], 0)
            self.assertEqual(me["bad_answers"], 3 * me["fallbacks"])

    def test_a_failing_model_service_stops_the_game_without_a_winner(self):
        def fail(*_):
            request = httpx.Request("POST", "http://test")
            raise anthropic.PermissionDeniedError("no access", response=httpx.Response(403, request=request), body=None)
        record = self.game(["haiku", "random"], StandIn(fail), plan=False)
        self.assertEqual((record["status"], record["winner"]), ("aborted", None))
        self.assertIn("no access", record["reason"])

    def test_a_saved_game_can_be_replayed(self):
        for names in (["random", "random"], ["random", "rules"], ["rules", "rules"]):
            record = self.game(names, seed=8)
            with redirect_stdout(io.StringIO()):
                view = self.engine.view(play.replay(self.engine, record), 0)
            self.assertEqual((view["result"]["text"], view["turn"]), (record["reason"], record["turns"]))

    def test_damage_counters_explain_that_picks_go_down_the_list(self):
        client = StandIn(lambda _, n: 0)
        for seed in range(1, 40):
            r = random.Random(seed)
            client._answers = lambda _, n: r.randrange(n)
            self.game(["haiku", "random"], client, seed)
            asked = [q["messages"][0]["content"] for q in client.requests if "for a damage counter" in q["messages"][0]["content"].split("DECISION:")[-1]]
            if asked:
                return self.assertTrue(all("the options above it are gone" in a for a in asked))
        self.fail("no game asked for damage counters")

    def page_game(self, folder, pilots, client):
        """Starts a game as the page does. Returns its number and a function that waits for the saved record."""
        self.page = Engine()  # its own, because PageGames plays every such game of an engine
        self.addCleanup(self.page.__exit__)
        results = Path(folder) / "games.jsonl"
        with redirect_stdout(io.StringIO()), mock.patch.object(sys, "__stdout__", io.StringIO()):
            play.PageGames(self.page, Service("bedrock", client), "costs money", True, results, Path(folder))
            form = {"deck0": "dragapult", "deck1": "lucario", "pilot0": pilots[0], "pilot1": pilots[1], "seed": 4}
            game = self.page._call("POST", "/api/new", form=form)["id"]

        def saved():
            for _ in range(600):
                if results.exists() and results.read_text().endswith("\n"):
                    return json.loads(results.read_text())
                time.sleep(0.05)
            self.fail("the game was not saved")
        return game, saved

    def test_a_model_plays_a_game_started_in_the_page(self):
        r = random.Random(3)
        with tempfile.TemporaryDirectory() as folder:
            _, saved = self.page_game(folder, ["haiku", "random"], StandIn(lambda _, n: r.randrange(n)))
            record = saved()
            self.assertIn("PLAN: even", (Path(folder) / record["log"]).read_text())
        self.assertEqual(record["status"], "finished", record["reason"])
        self.assertEqual([p["by_engine"] for p in record["players"]], [False, True])
        view = self.page.view(play.replay(self.page, record), 0)
        self.assertEqual((view["result"]["text"], view["turn"]), (record["reason"], record["turns"]))

    def test_a_person_plays_a_model_and_stops(self):
        with tempfile.TemporaryDirectory() as folder:
            game, saved = self.page_game(folder, ["human", "haiku"], StandIn(lambda *_: 0))
            answered = 0
            for _ in range(400):
                view = self.page.view(game, 0)
                if answered == 5:
                    break
                if view["decision"]["human"]:
                    self.page.answer(game, 0, 0, view["t"])
                    answered += 1
                time.sleep(0.02)
            time.sleep(4)  # the program looks for an answer twice a second
            self.page.stop(game, "stopped by the user")
            record = saved()
        self.assertEqual(record["status"], "aborted")
        self.assertIn("stopped by the user", record["reason"])
        self.assertGreaterEqual(len(record["moves"]), 5)

    def test_the_page_learns_that_a_model_failed(self):
        def fail(*_):
            raise anthropic.APIConnectionError(request=httpx.Request("POST", "http://test"))
        with tempfile.TemporaryDirectory() as folder:
            game, saved = self.page_game(folder, ["haiku", "random"], StandIn(fail))
            self.assertEqual(saved()["status"], "aborted")
            time.sleep(0.3)
        self.assertIn("APIConnectionError", self.page.view(game, 0)["stopped"])

    def test_a_turn_that_never_ends_is_cut(self):
        class Endless(play.RandomPlayer):
            """Moves Energy around for as long as it can. Mega Venusaur ex allows that without limit."""
            asked = Counter()

            def choose(self, view):
                self.asked[view["turn"]] += 1
                moves = [o["i"] for o in view["decision"]["options"] if "Solar Transfer" in o["label"]]
                return (moves[0], "") if moves else super().choose(view)

        with mock.patch.object(play, "RandomPlayer", Endless), redirect_stdout(io.StringIO()):
            record = play.play_game(self.engine, ["random", "random"], ["top10/mega_venusaur"] * 2, 1, False)
        self.assertEqual(record["status"], "finished", record["reason"])
        self.assertEqual(max(Endless.asked.values()), play.TURN_LIMIT)
        self.assertGreater(sum(p["cut_turns"] for p in record["players"]), 0)

    def test_every_deck_in_the_page_is_read_as_the_engine_reads_it(self):
        for deck in self.engine._call("GET", "/api/meta")["decks"]:
            game = self.engine.new_game([deck["text"]] * 2, ["human", "human"], 1)
            me = self.engine._call("GET", "/api/view", {"id": game, "seat": 0, "all": 1})["players"][0]
            # Before the first decision every card is in the hand, the deck or the Prize cards.
            dealt = Counter(c["d"] for pile in ("hand", "deckCards", "prizeCards") for c in me[pile] or [])
            self.assertEqual(dealt.total(), 60, deck["name"])
            self.assertEqual(board.parse_deck(deck["text"], self.engine.cards), dealt, deck["name"])

    def test_the_key_in_use_decides_who_pays(self):
        keys = {"AWS_BEARER_TOKEN_BEDROCK": "a", "AWS_REGION": "us-east-1", "ANTHROPIC_API_KEY": "c"}

        def chosen(*names, wanted=None, **more):
            with mock.patch.dict(os.environ, {k: keys[k] for k in names} | more, clear=True):
                return choose_service(wanted).name

        bedrock, claude = ("AWS_BEARER_TOKEN_BEDROCK", "AWS_REGION"), ("ANTHROPIC_API_KEY",)
        self.assertEqual(chosen(*bedrock), "bedrock")
        self.assertEqual(chosen(*claude), "claude")
        self.assertEqual(chosen(*bedrock, *claude, wanted="claude"), "claude")
        self.assertEqual(chosen(*bedrock, *claude, MODEL_PROVIDER="bedrock"), "bedrock")
        for names, wanted in (((), None), ((*bedrock, *claude), None), (bedrock, "claude"), (claude, "bedrock")):
            with self.assertRaises(ServiceError):
                chosen(*names, wanted=wanted)

    def test_a_game_through_the_claude_platform_client(self):
        """The real SDK client sends real requests, to a server on this computer."""
        seen = []

        class Api(BaseHTTPRequestHandler):
            def do_POST(self):
                q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers["X-Api-Key"], q))
                plan = "plan your whole turn" in q["messages"][0]["content"]
                call = ("plan_turn", {"situation": "even", "steps": ["attack"]}) if plan else ("choose_option", {"reason": "x", "option": 0})
                body = json.dumps({
                    "id": "msg_1", "type": "message", "role": "assistant", "model": q["model"], "stop_reason": "tool_use",
                    "stop_sequence": None, "usage": {"input_tokens": 3, "output_tokens": 1},
                    "content": [{"type": "tool_use", "id": "toolu_1", "name": call[0], "input": call[1]}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = {"ANTHROPIC_API_KEY": "test-key", "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}"}
        with mock.patch.dict(os.environ, env, clear=True):
            service = choose_service("claude")
        with redirect_stdout(io.StringIO()):
            record = play.play_game(self.engine, ["haiku", "sonnet"], DECKS, 5, True, service)
        self.assertEqual(record["status"], "finished", record["reason"])
        self.assertEqual([(p["provider"], p["model"], p["fallbacks"]) for p in record["players"]],
                         [("claude", "claude-haiku-4-5", 0), ("claude", "claude-sonnet-5-6", 0)])
        self.assertEqual({(path, key) for path, key, _ in seen}, {("/v1/messages", "test-key")})
        # A model that has the other tool too may use that one.
        self.assertEqual({tuple(t["name"] for t in q["tools"]) for _, _, q in seen}, {("plan_turn",), ("choose_option",)})
        # Both think. A forced tool would prevent that.
        self.assertEqual({(q["model"], q["thinking"]["type"], q["tool_choice"]["type"]) for _, _, q in seen},
                         {("claude-haiku-4-5", "enabled", "auto"), ("claude-sonnet-5-6", "adaptive", "auto")})

    def test_models_get_the_kind_of_thinking_they_know(self):
        """From "Thinking types by model" in the Claude documentation. The other kind is an error."""
        fixed = {m for m in [*PRICES, *MODELS["bedrock"].values()] if thinking(m)["type"] == "enabled"}
        self.assertEqual(fixed, {"claude-opus-4-5", "claude-haiku-4-5", MODELS["bedrock"]["haiku"], MODELS["bedrock"]["sonnet"]})


if __name__ == "__main__":
    unittest.main()
