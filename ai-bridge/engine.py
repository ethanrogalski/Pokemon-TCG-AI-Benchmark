"""Starts the game engine (the `viewer` program of ptcg-engine) and talks to it over HTTP on this computer."""
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_DIR = Path(__file__).resolve().parents[2] / "ptcg-engine"
DECKS = Path(__file__).resolve().parent / "decks"


class EngineError(Exception):
    """The engine refused a request or stopped."""


class Engine:
    def __init__(self, folder=None):
        self.folder = Path(folder or os.environ.get("PTCG_ENGINE_DIR") or DEFAULT_DIR)
        program = self.folder / "target" / "release" / "viewer"
        if not program.exists():
            raise EngineError(f"The engine is not built: {program} is missing. See 'Setup' in README.md.")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        # The page offers our deck lists first, then the engine's own.
        decks = os.pathsep.join(map(str, (DECKS, self.folder / "data" / "decks")))
        # Ctrl+C reaches every program of the terminal. The engine ignores it, so a running game can still be finished.
        self._process = subprocess.Popen(
            ["/bin/sh", "-c", 'trap "" INT; exec "$0" "$1"', str(program), str(port)], cwd=self.folder, env={"PTCG_DECKS": decks} | os.environ, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self.cards = self._first_answer()
        self.version = subprocess.run(
            ["git", "describe", "--always", "--dirty"], cwd=self.folder, capture_output=True, text=True
        ).stdout.strip()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._process.terminate()
        self._process.wait(timeout=5)

    def _first_answer(self):
        for _ in range(100):
            if self._process.poll() is not None:
                break
            try:
                return self._call("GET", "/api/cards")
            except urllib.error.URLError:
                time.sleep(0.05)
        raise EngineError("The engine did not start.")

    def _call(self, method, path, query=None, form=None):
        url = self.url + path + ("?" + urllib.parse.urlencode(query) if query else "")
        body = urllib.parse.urlencode(form or {}).encode() if method == "POST" else None
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body, method=method), timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise EngineError(json.load(e).get("error", str(e))) from None

    def new_game(self, decks, pilots, seed):
        """`decks` are two deck lists as text. A pilot is `human` when this program answers for that seat."""
        form = {"list0": decks[0], "list1": decks[1], "pilot0": pilots[0], "pilot1": pilots[1], "seed": seed}
        return self._call("POST", "/api/new", form=form)["id"]

    def view(self, game, seat, position=None):
        """The position as that seat may see it: hidden cards are left out by the engine."""
        query = {"id": game, "seat": seat} | ({} if position is None else {"t": position})
        return self._call("GET", "/api/view", query)

    def answer(self, game, seat, option, position):
        return self._call("POST", "/api/act", {"id": game, "seat": seat, "i": option, "t": position})

    def stop(self, game, why):
        self._call("POST", "/api/stop", {"id": game, "why": why})

    def offer_models(self, models, note):
        """Lists the models (name to model ID) in the page's "New game" dialog, with a note about them."""
        pairs = [pair for name, title in models.items() for pair in (("name", name), ("title", title))]
        self._call("POST", "/api/outside", form=[*pairs, ("note", note)])

    def model_games(self):
        """The games that were started in the page with a model."""
        return self._call("GET", "/api/outside")

    def run_pilots(self, game):
        """Lets the engine's own pilots play until this program has to answer or the game is over."""
        while self._call("POST", "/api/step", {"id": game, "seat": 0, "mode": "game"})["more"]:
            pass

    def page_link(self):
        return self.url + "/"

    def watch_link(self, game):
        return f"{self.url}/#game={game}&seat=0&all=1&watch=1"
