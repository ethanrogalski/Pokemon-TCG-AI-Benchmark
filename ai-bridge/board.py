"""Turns a position from the engine into text for a model. Everything here comes from what that seat may see."""
from collections import Counter

TYPES = ["Grass", "Fire", "Water", "Lightning", "Psychic", "Fighting", "Darkness", "Metal", "Dragon", "Colorless"]
# Decisions that may ask for several cards or Pokémon, one at a time. The engine offers each combination in one way
# only: after a pick, what stood above it in the list is not offered again.
IN_LIST_ORDER = ("Counter", "Discard", "Search", "Recover", "Hand", "Own", "Target")
KNOCK_OUT = {"always": "Knocks it Out", "sometimes": "may Knock it Out", "never": "does not Knock it Out"}


def card_text(card):
    """A card as printed."""
    head = f"{card['name']} ({card['line']}"
    if card["kind"] == "Pokemon":
        if card["from"]:
            head += f", evolves from {card['from']}"
        head += f", {TYPES[card['type']]}, {card['hp']} HP, retreat {card['retreat']}"
        if card["weak"] is not None:
            head += f", weak to {TYPES[card['weak']]}"
        if card["resist"]:
            head += f", resists {TYPES[card['resist'][0]]} -{card['resist'][1]}"
        head += f", worth {card['prizes']} Prize{'s' if card['prizes'] > 1 else ''}"
    if card["labels"]:
        head += ", " + ", ".join(card["labels"])
    lines = [head + ")"]
    lines += [f"Ability {a['name']}: {a['text']}" for a in card["abilities"]]
    for a in card["attacks"]:
        damage = f" {a['damage']} damage" if a["damage"] else ""
        lines.append(f"Attack {a['name']} [{a['cost']}]{damage}" + (f": {a['text']}" if a["text"] else ""))
    if card["text"]:
        lines.append(card["text"])
    return "\n    ".join(lines)


def parse_deck(text, cards):
    """Deck list lines such as '4 Dreepy ASC 158' as a Counter of card numbers. Reads them as the engine does
    (`sim/src/deck.rs`): by set code, and by name for Trainers and Energy whose printing it doesn't know."""
    by_code, by_name = {}, {}
    for d, card in enumerate(cards):
        if card:
            for code in card["codes"]:
                by_code.setdefault(code, d)
            if card["kind"] != "Pokemon":
                by_name.setdefault(card["name"], d)
    deck = Counter()
    for line in map(str.strip, text.splitlines()):
        if not line or line.startswith("#"):
            continue
        count, *words = line.replace("’", "'").split()
        keys = (by_code.get(" ".join(words[-2:])), by_name.get(" ".join(words)), by_name.get(" ".join(words[:-2])))
        deck[next(d for d in keys if d is not None)] += int(count)
    return deck


def deck_text(deck, cards):
    return "\n".join(f"- {n}x {card_text(cards[d])}" for d, n in deck.items())


def deck_choice(decks, cards):
    """Several decks to choose from: `decks` is a list of (title, deck). The text of each card is given once."""
    lines = []
    for k, (title, deck) in enumerate(decks):
        lines += [f"DECK {k}: {title}", "  " + ", ".join(f"{n}x {cards[d]['name']}" for d, n in deck.items()), ""]
    used = sorted({d for _, deck in decks for d in deck})
    return "\n".join(lines + ["TEXT OF ALL CARDS IN THESE DECKS:"] + [f"- {card_text(cards[d])}" for d in used])


def _names(ids, cards):
    counts = Counter(cards[d]["name"] for d in ids)
    return ", ".join(f"{n}x {name}" if n > 1 else name for name, n in counts.items()) or "none"


def _pokemon(slot, cards, where):
    if "cards" not in slot:
        return f"{where}: face down"
    top = cards[slot["cards"][-1]["d"]]
    left = slot["hp"] - slot["damage"]
    energy = []
    for e in slot["energy"]:
        name = cards[e["d"]]["name"]
        if cards[e["d"]]["line"] != "Basic Energy":
            gives = "/".join(t for k, t in enumerate(TYPES) if e["mask"] >> k & 1)
            name += f" (gives {e['n']} {gives if e['mask'].bit_count() < len(TYPES) - 1 else 'of any type'})"
        energy.append(name)
    parts = [f"{where}: {top['name']}, {left}/{slot['hp']} HP", f"Energy: {', '.join(energy) or 'none'}"]
    if slot["tools"]:
        parts.append("Tool: " + ", ".join(cards[t["d"]]["name"] for t in slot["tools"]))
    if len(slot["cards"]) > 1:
        parts.append("evolved from " + " > ".join(cards[c["d"]]["name"] for c in slot["cards"][:-1]))
    if slot["cond"]:
        parts.append("Special Conditions: " + ", ".join(slot["cond"]))
    if slot["fx"]:
        parts.append("Effects: " + "; ".join(slot["fx"]))
    if slot["noAbility"]:
        parts.append("its Ability does not work now")
    if slot["retreat"] != top["retreat"]:
        parts.append(f"retreat costs {slot['retreat']} now")
    if slot["weak"] != top["weak"]:
        parts.append(f"weak to {TYPES[slot['weak']] if slot['weak'] is not None else 'nothing'} now")
    return " | ".join(parts)


def _side(player, cards):
    lines = [
        "  " + _pokemon(slot, cards, "Active" if k == 0 else f"Bench {k}")
        for k, slot in enumerate(player["slots"])
        if slot
    ]
    if player["fx"]:
        lines.append("  Effects on this player: " + "; ".join(player["fx"]))
    return lines or ["  no Pokémon in play"]


def _face_up(player):
    """The Pokémon in play that can be seen. During setup the opponent's are face down."""
    return [slot for slot in player["slots"] if slot and "cards" in slot]


def _seen(player):
    """Every visible card of a player: hand, discard pile and in play."""
    piles = player["hand"] + player["discard"]
    for slot in _face_up(player):
        piles = piles + slot["cards"] + slot["energy"] + slot["tools"]
    return [c for c in piles if c]


def _recent(view, seat):
    """What happened since this player's previous turn ended."""
    since = max((e["turn"] for e in view["log"] if e["p"] == seat and e["turn"] < view["turn"]), default=0)
    lines = []
    for e in view["log"]:
        if e["turn"] > since or view["turn"] <= 1:
            lines.append(f"  [turn {e['turn']}] {e['text']}" + "".join(f"; {n}" for n in e["notes"]))
    return lines or ["  nothing yet"]


def describe(view, deck, cards):
    """The board as text. `deck` is the player's own deck list (see `parse_deck`)."""
    seat = view["seat"]
    me, foe = view["players"][seat], view["players"][1 - seat]
    shared = view["stadium"] + view["playing"]
    mine = [c["d"] for c in _seen(me) + [c for c in shared if c["id"] // 60 == seat]]
    unseen = deck - Counter(mine)

    lines = [f"You are Player {seat + 1}. The opponent is Player {2 - seat}."]
    if view["setup"]:
        lines.append("The game is being set up.")
    else:
        whose = "your" if view["cur"] == seat else "the opponent's"
        first = " This is the first turn of the game." if view["turn"] == 1 else ""
        lines.append(f"Turn {view['turn']}, {whose} turn.{first}")
        if view["cur"] == seat:
            left = [name for key, name in (
                ("energy", "attach an Energy from your hand"), ("supporter", "play a Supporter"),
                ("retreat", "retreat"), ("stadium", "play a Stadium")) if not view["used"][key]]
            lines.append("Not used yet this turn: " + (", ".join(left) or "nothing, all once-per-turn actions are done") + ".")
    lines += [f"Prize cards left: you {me['prizes']}, opponent {foe['prizes']}. Cards in deck: you {me['deck']}, opponent {foe['deck']}.", ""]

    lines += ["YOUR POKÉMON:"] + _side(me, cards) + ["", "OPPONENT'S POKÉMON:"] + _side(foe, cards) + [""]
    lines.append("STADIUM IN PLAY: " + _names([c["d"] for c in view["stadium"]], cards))
    if view["playing"]:
        lines.append("CARD BEING PLAYED: " + _names([c["d"] for c in view["playing"]], cards))
    lines.append("")

    hand = Counter(c["d"] for c in me["hand"] if c)
    lines.append(f"YOUR HAND ({len(me['hand'])}):")
    lines += [f"  - {n}x {card_text(cards[d])}" for d, n in hand.items()] or ["  empty"]
    lines.append("STILL IN YOUR DECK OR PRIZE CARDS: " + _names(unseen.elements(), cards))
    lines.append("YOUR DISCARD PILE: " + _names([c["d"] for c in me["discard"]], cards))
    lines.append(f"OPPONENT'S HAND: {len(foe['hand'])} cards")
    lines.append("OPPONENT'S DISCARD PILE: " + _names([c["d"] for c in foe["discard"]], cards))

    foreign = {c["d"] for slot in _face_up(foe) for c in slot["cards"] + slot["energy"] + slot["tools"]}
    foreign |= {c["d"] for c in view["stadium"]}
    texts = [d for d in sorted(foreign - set(deck)) if cards[d]["line"] != "Basic Energy"]
    if texts:
        lines += ["", "TEXT OF THE OPPONENT'S CARDS IN PLAY THAT ARE NOT IN YOUR DECK:"]
        lines += [f"  - {card_text(cards[d])}" for d in texts]

    lines += ["", "SINCE YOUR LAST TURN:"] + _recent(view, seat)
    return "\n".join(lines)


def option_text(option):
    text = option["label"]
    if option["kind"] == "end":
        text += " without attacking"
    if p := option.get("preview"):
        damage = str(p["min"]) if p["min"] == p["max"] else f"{p['min']} to {p['max']}"
        text += f" -> {damage} damage to the opponent's Active Pokémon, {KNOCK_OUT[p['ko']]}. Ends your turn"
    return text


def question(view):
    """The decision with its numbered options."""
    d = view["decision"]
    head = [f"DECISION: {d['question']}"]
    if d["why"] in IN_LIST_ORDER and len(d["options"]) > 1:
        head.append("If more than one pick is needed, go from top to bottom: after this pick, the options above it are gone.")
        if d["why"] == "Counter":
            head.append("You may pick the same Pokémon again. If you pick the last one in the list, it gets all the remaining counters.")
    return "\n".join(head + ["OPTIONS:"] + [f"  {o['i']}: {option_text(o)}" for o in d["options"]])
