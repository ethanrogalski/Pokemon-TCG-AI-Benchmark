"""Writes the most played tournament decks to decks/top10, from events that ptcg-engine's meta/fetch.py downloaded.

    (cd ../../ptcg-engine && python3 -I meta/fetch.py)     # 7 minutes, free
    uv run python top_decks.py ../../ptcg-engine/data/tournaments

An archetype's place is its number of players. Its list is the exact 60 cards that most of them brought and the engine can
play, and among equals the best placed one. New lists start a new ranking: `league.py` warns when a file mixes them.
"""
import sys
import tempfile
from pathlib import Path

from engine import DECKS, DEFAULT_DIR

sys.path.insert(0, str(DEFAULT_DIR / "meta"))
from common import load_events, slug
from export_lists import check, collect

COUNT = 10


def main():
    events = load_events(sys.argv[1])
    if not events:
        sys.exit(f"No events in {sys.argv[1]}")
    lists, players = collect(events)
    out = DECKS / "top10"
    out.mkdir(exist_ok=True)
    for old in out.glob("*.txt"):
        old.unlink()
    days = sorted(e["details"]["date"][:10] for e in events)
    # "Other" is everything that the tournament site could not name, not one deck.
    for name in [n for n, _ in players.most_common() if n != "Other"][:COUNT]:
        with tempfile.TemporaryDirectory() as folder:
            files = {}
            for k, (_, text, brought) in enumerate(lists[name]):
                path = Path(folder) / f"{k}.txt"
                path.write_text(text, encoding="utf-8")
                files[str(path)] = (text, brought)
            verdict = check(str(DEFAULT_DIR / "target" / "release" / "decks"), list(files))
        text, brought = max((files[f] for f, problem in verdict.items() if problem is None), key=lambda x: x[1])
        head = f"# {name}: brought by {players[name]} players at {len(events)} events, {days[0]} to {days[-1]}. This exact list: {brought}.\n"
        (out / f"{slug(name)}.txt").write_text(head + text, encoding="utf-8")
        print(head.strip("# \n"))


if __name__ == "__main__":
    main()
