"""
agent.py — AI decision engine for the Pokemon TCG bot.

Swap this file (or change the import in bot.py) to use a different AI provider.

Contract:
    get_ai_action(players, game_state, my_index, card_names, card_lookup)
        -> (action_name: str, action_input: dict)

    action_name values:
        "play_card"  -> { hand_index: int, target_slot: "BOARD"|"ACTIVE"|"BENCH", bench_index?: int }
        "attack"     -> { attack_name: str }
        "retreat"    -> { bench_index: int }
        "pass_turn"  -> {}
"""

import anthropic
import json as _json
import os as _os
from models import ACTIVE_MODEL

anthropic_client = anthropic.AnthropicBedrock()

CARD_TYPE_NAMES = {
    0: "Any", 1: "Grass", 2: "Fire", 3: "Water", 4: "Lightning",
    5: "Psychic", 6: "Fighting", 7: "Dark", 8: "Metal", 9: "Colorless",
    10: "Fairy", 11: "Dragon", 12: "None",
}

CONDITION_NAMES = {
    0: "Paralyzed", 1: "Confused", 2: "Asleep", 3: "Poisoned", 4: "Burned",
}

STAGE_NAMES = {
    1: "Restored", 2: "Basic", 3: "Stage1", 4: "Stage2", 5: "VMAX", 6: "VSTAR",
    7: "V-UNION", 8: "LEGEND", 9: "Mega", 10: "BREAK", 11: "LV.X",
}

TRAINER_TYPE_NAMES = {0: "Item", 1: "Supporter", 2: "Stadium", 3: "Tool"}
ENERGY_TYPE_NAMES = {0: "Basic Energy", 1: "Special Energy"}

def card_type_label(info) -> str:
    super_type = (info or {}).get("superType")
    if super_type == 1:
        parts = ["Pokemon", STAGE_NAMES.get(info.get("stage"), "")]
        if info.get("evolvesFrom"):
            parts.append(f"evolves from {info['evolvesFrom']}")
        return ", ".join(p for p in parts if p)
    if super_type == 2:
        return TRAINER_TYPE_NAMES.get(info.get("trainerType"), "Trainer")
    if super_type == 3:
        return ENERGY_TYPE_NAMES.get(info.get("energyType"), "Energy")
    return "Unknown"

def _energy_name(code) -> str:
    if isinstance(code, int):
        return CARD_TYPE_NAMES.get(code, str(code))
    return str(code)

ABILITY_USED = 0  # BoardEffect.ABILITY_USED

def _condition_name(code) -> str:
    if isinstance(code, int):
        return CONDITION_NAMES.get(code, str(code))
    return str(code)

_PROMPT_PATH = _os.path.join(_os.path.dirname(__file__), "prompts", "pokemon_tcg_ai_prompt.md")
with open(_PROMPT_PATH, encoding="utf-8") as _f:
    SYSTEM_PROMPT = _f.read()

from prompts.rejection_messages import explain_rejection
from prompts.tools import build_action_tools


def get_card_name(card_id, card_names):
    if isinstance(card_id, int) and 0 <= card_id < len(card_names):
        return card_names[card_id]
    return "Unknown"


def _parse_damage(dmg) -> int:
    if isinstance(dmg, int):
        return dmg
    if isinstance(dmg, str):
        digits = ''.join(c for c in dmg if c.isdigit())
        return int(digits) if digits else 0
    return 0


def _preview_line(preview, hp_left) -> str:
    """One attack's result as the game server simulated it (see previewAttacks in ptcg-server)."""
    name, kind = preview["attack"], preview["kind"]
    if kind == "coin":
        return f"{name}: depends on a coin flip"
    if kind == "hidden":
        return f"{name}: depends on hidden cards"
    if kind == "blocked":
        return f"{name}: cannot be used right now ({preview['reason']})"
    if kind == "unknown":
        return f"{name}: damage could not be calculated, read the attack text"
    low, high, knock_out = preview["min"], preview["max"], preview["knockOut"]
    damage = f"{low} damage" if low == high else f"{low} to {high} damage, depending on your choices"
    if knock_out == "always":
        return f"{name}: {damage}, KNOCKS OUT"
    if knock_out == "sometimes":
        return f"{name}: {damage}, KNOCKS OUT with the right choices"
    return f"{name}: {damage}, leaves {hp_left - high} HP"


def compute_tactical_summary(players, my_index, card_names, card_lookup, attack_previews) -> str:
    opp_slot = players[1 - my_index].get("active", {})
    opp_poke = describe_pokemon_slot(opp_slot, card_names, card_lookup)
    if not opp_poke or not attack_previews:
        return ""
    hp_left = max(0, opp_poke["hp"] - opp_poke["damage"])
    lines = [f"Your attacks right now against {opp_poke['name']} ({hp_left} HP left), with all card effects included:"]
    lines += [f"  {_preview_line(p, hp_left)}" for p in attack_previews]
    return "\nTACTICAL SUMMARY:\n" + "\n".join(f"  {l}" for l in lines)


def describe_pokemon_slot(poke_list, card_names, card_lookup):
    if not poke_list or not poke_list.get("cards"):
        return None
    # Iterate from the end to find the top Pokémon card (skipping attached tools)
    active_id = poke_list["cards"][-1]
    for card_id in reversed(poke_list["cards"]):
        info = card_lookup.get(get_card_name(card_id, card_names), {})
        if info.get("superType") == 1:  # SuperType.POKEMON
            active_id = card_id
            break
    name = get_card_name(active_id, card_names)
    damage = poke_list.get("damage", 0)
    card_info = card_lookup.get(name, {})
    # The server recomputes hpBonus from every card in play (Tools, Stadiums, Energy, Abilities) before each update.
    hp_bonus = poke_list.get("hpBonus") or 0
    hp = card_info.get("hp", "?")
    if isinstance(hp, int):
        hp += hp_bonus

    energy_ids = []
    energies_field = poke_list.get("energies")
    if isinstance(energies_field, dict):
        energy_ids = energies_field.get("cards", [])
    energies = [get_card_name(e, card_names) for e in energy_ids]

    attacks = card_info.get("attacks", [])
    abilities = card_info.get("powers", [])
    retreat = card_info.get("retreat", [])
    conditions = poke_list.get("specialConditions", [])
    tools = [
        (t.get("fullName") or get_card_name(t.get("id", t.get("index")), card_names)) if isinstance(t, dict)
        else get_card_name(t, card_names)
        for t in poke_list.get("tools") or []
    ]

    return {
        "name": name,
        "hp": hp,
        "hp_bonus": hp_bonus,
        "damage": damage,
        "energies": energies,
        "attacks": attacks,
        "abilities": abilities,
        "retreat": retreat,
        "conditions": conditions,
        "tools": tools,
        "payable_attacks": poke_list.get("payableAttacks") or [],
        "weakness": card_info.get("weakness") or [],
        "resistance": card_info.get("resistance") or [],
        "ability_used": ABILITY_USED in (poke_list.get("boardEffect") or []),
    }


def find_evolutions(slot, player, turn, card_names, card_lookup) -> list[str]:
    """Hand cards that can evolve this Pokemon right now. The server lists which hand cards are playable at all."""
    poke = describe_pokemon_slot(slot, card_names, card_lookup)
    if not poke or (slot.get("pokemonPlayedTurn", 0) >= turn and not slot.get("canEvolveThisTurn")):
        return []
    base_name = card_lookup.get(poke["name"], {}).get("name")
    playable = set(player.get("playableCardIds") or [])
    found = []
    for i, card_id in enumerate(player["hand"]["cards"]):
        name = get_card_name(card_id, card_names)
        if card_id in playable and base_name and card_lookup.get(name, {}).get("evolvesFrom") == base_name:
            found.append(f"{name} (hand_index {i})")
    return found


# Takes game state and turns it into string describing the current situation.
# Fed into Claude.
def build_state_prompt(players, game_state, my_index, card_names, card_lookup, supporter_played_this_turn=False, energy_attached_this_turn=False, attack_previews=None):
    me = players[my_index]
    opp = players[1 - my_index]

    turn = game_state.get("turn", "?")
    my_prizes = sum(len(p.get("cards", [])) for p in me.get("prizes", []))
    opp_prizes = sum(len(p.get("cards", [])) for p in opp.get("prizes", []))

    hand_lines = []
    for i, card_id in enumerate(me["hand"]["cards"]):
        name = get_card_name(card_id, card_names)
        info = card_lookup.get(name, {})
        card_text = info.get("text", "").replace("\n", " ").strip()
        text_suffix = f" — {card_text}" if card_text and info.get("superType") != 1 else ""  # skip text for Pokemon (shown via attacks/abilities)
        hand_lines.append(f"  [{i}] {name} ({card_type_label(info)}){text_suffix}")

    my_active = describe_pokemon_slot(me.get("active"), card_names, card_lookup)
    my_bench = [
        (i, describe_pokemon_slot(b, card_names, card_lookup))
        for i, b in enumerate(me.get("bench", []))
    ]
    my_bench = [(i, b) for i, b in my_bench if b]

    opp_active = describe_pokemon_slot(opp.get("active"), card_names, card_lookup)
    opp_bench = [
        describe_pokemon_slot(b, card_names, card_lookup) for b in opp.get("bench", [])
    ]
    opp_bench = [b for b in opp_bench if b]

    lines = [
        f"=== POKEMON TCG - Turn {turn} ===",
        f"Prize cards remaining — You: {my_prizes} | Opponent: {opp_prizes}",
        "",
        f"YOUR HAND ({len(me['hand']['cards'])} cards):",
        *(hand_lines if hand_lines else ["  (empty)"]),
        "",
        "YOUR ACTIVE POKEMON:",
    ]

    def _fmt_attack_mine(a, payable):
        cost = a.get("cost", [])
        cost_str = '+'.join(_energy_name(c) for c in cost) or "none"
        usable = "CAN USE" if a["name"] in payable else "CANNOT USE - attached Energy does not pay this cost"
        text = a.get("text", "")
        effect = f" — {text}" if text else ""
        return f"    {a['name']} [{a.get('damage', '?')} dmg, cost: {cost_str}]{effect} ({usable})"

    def _fmt_attack_opp(a):
        cost = a.get("cost", [])
        cost_str = '+'.join(_energy_name(c) for c in cost) or "none"
        text = a.get("text", "")
        effect = f" — {text}" if text else ""
        return f"    {a['name']} [{a.get('damage', '?')} dmg, cost: {cost_str}]{effect}"

    def _fmt_ability(p, used):
        note = " (ALREADY USED this turn)" if used else ""
        return f"    [Ability] {p.get('name', '?')}{note}: {p.get('text', '')}"

    def _fmt_retreat(retreat):
        if not retreat:
            return "free"
        return '+'.join(_energy_name(c) for c in retreat)

    def _fmt_type_mods(mods, default):
        return ', '.join(
            f"{_energy_name(m.get('type'))} ({default if m.get('value') is None else format(m['value'], '+d')})" for m in mods
        ) or "none"

    def _append_pokemon_lines(lines, poke, is_mine=True, slot=None):
        hp_note = f" (includes {poke['hp_bonus']:+d} from card effects)" if poke["hp_bonus"] else ""
        lines += [
            f"  {poke['name']} | HP: {poke['hp']}{hp_note} | Damage taken: {poke['damage']} "
            f"| Retreat cost: {_fmt_retreat(poke['retreat'])}",
            f"  Energy attached: {', '.join(poke['energies']) if poke['energies'] else 'none'}",
            f"  Tool: {', '.join(poke['tools']) or 'none'}",
            f"  Weakness: {_fmt_type_mods(poke['weakness'], '2x')}",
            f"  Resistance: {_fmt_type_mods(poke['resistance'], '-30')}",
            f"  Conditions: {', '.join(_condition_name(c) for c in poke['conditions']) if poke['conditions'] else 'none'}",
        ]
        evolutions = find_evolutions(slot, me, turn, card_names, card_lookup) if slot else []
        if evolutions:
            lines.append(f"  CAN EVOLVE NOW with: {', '.join(evolutions)}")
        if poke["abilities"]:
            lines.append("  Abilities:")
            lines += [_fmt_ability(p, poke["ability_used"]) for p in poke["abilities"]]
        if poke["attacks"]:
            lines.append("  Attacks:")
            if is_mine:
                lines += [_fmt_attack_mine(a, poke["payable_attacks"]) for a in poke["attacks"]]
            else:
                lines += [_fmt_attack_opp(a) for a in poke["attacks"]]
        else:
            lines.append("  Attacks: unknown (use your knowledge of this card)")


    if my_active:
        _append_pokemon_lines(lines, my_active, is_mine=True, slot=me["active"])
    else:
        lines.append("  (none - you must play a Basic Pokemon to Active)")

    lines += ["", "YOUR BENCH:"]
    if my_bench:
        for slot_i, b in my_bench:
            lines.append(f"  [bench_index={slot_i}]")
            _append_pokemon_lines(lines, b, is_mine=True, slot=me["bench"][slot_i])
    else:
        lines.append("  (empty)")

    lines += ["", "OPPONENT'S ACTIVE POKEMON:"]
    if opp_active:
        _append_pokemon_lines(lines, opp_active, is_mine=False)
    else:
        lines.append("  (none)")

    lines += ["", "OPPONENT'S BENCH:"]
    if opp_bench:
        for b in opp_bench:
            _append_pokemon_lines(lines, b, is_mine=False)
    else:
        lines.append("  (empty)")

    def _fmt_discard(player):
        discard_ids = player.get("discard", {}).get("cards", [])
        if not discard_ids:
            return ["  (empty)"]
        from collections import Counter
        name_counts = Counter(get_card_name(c, card_names) for c in discard_ids)
        result = []
        seen = set()
        for card_id in discard_ids:
            name = get_card_name(card_id, card_names)
            if name in seen:
                continue
            seen.add(name)
            count_str = f" x{name_counts[name]}" if name_counts[name] > 1 else ""
            info = card_lookup.get(name, {})
            super_type = info.get("superType")
            if super_type == 1:  # Pokemon
                result.append(f"  {name}{count_str} ({card_type_label(info)} | HP: {info.get('hp', '?')})")
                for p in info.get("powers", []):
                    result.append(f"    [Ability] {p.get('name', '?')}: {p.get('text', '')}")
                for a in info.get("attacks", []):
                    cost_str = '+'.join(_energy_name(c) for c in a.get("cost", []))
                    text = a.get("text", "")
                    effect = f" — {text}" if text else ""
                    result.append(f"    {a['name']} [{a.get('damage', '?')} dmg, cost: {cost_str}]{effect}")
            else:
                card_text = info.get("text", "")
                result.append(f"  {name}{count_str} ({card_type_label(info)}){': ' + card_text if card_text else ''}")
        return result

    # Build evolution opportunities: match hand evolution cards to in-play Pokemon they can evolve
    evo_lines = []
    in_play = []
    if my_active:
        in_play.append(("ACTIVE", None, my_active["name"]))
    for slot_i, b in my_bench:
        in_play.append(("BENCH", slot_i, b["name"]))

    for i, card_id in enumerate(me["hand"]["cards"]):
        name = get_card_name(card_id, card_names)
        info = card_lookup.get(name, {})
        if info.get("superType") != 1:
            continue
        evolves_from = info.get("evolvesFrom", "")
        if not evolves_from:
            continue
        for slot_label, bench_idx, in_play_name in in_play:
            if in_play_name.lower() == evolves_from.lower():
                target = slot_label if slot_label == "ACTIVE" else f"BENCH slot {bench_idx}"
                final_attacks = info.get("attacks", [])
                min_cost = min((len(a.get("cost", [])) for a in final_attacks), default="?")
                evo_lines.append(
                    f"  Hand [{i}] {name} can evolve your {in_play_name} ({target}) — "
                    f"use play_card(hand_index={i}, target_slot='{slot_label}'"
                    + (f", bench_index={bench_idx}" if bench_idx is not None else "")
                    + f") | {name} cheapest attack costs {min_cost} energy"
                )

    if evo_lines:
        lines += ["", "EVOLUTION OPPORTUNITIES (use these before attaching energy or attacking):"]
        lines += evo_lines
    else:
        lines += ["", "EVOLUTION OPPORTUNITIES: none available this turn"]

    lines += ["", "YOUR DISCARD PILE:"]
    lines += _fmt_discard(me)

    lines += ["", "OPPONENT'S DISCARD PILE:"]
    lines += _fmt_discard(opp)

    my_deck_count = len(me.get("deck", {}).get("cards", []))
    opp_deck_count = len(opp.get("deck", {}).get("cards", []))
    lines.append(f"\nDECK SIZES: You {my_deck_count} | Opponent {opp_deck_count}")

    stadium_card = None
    for p in players:
        cards = p.get("stadium", {}).get("cards", [])
        if cards:
            stadium_card = get_card_name(cards[0], card_names)
            break
    lines.append(f"\nSTADIUM IN PLAY: {stadium_card or 'none'}")

    chat_lines = [
        f"  {'You' if log.get('client') == my_index else 'Opponent'}: {log.get('params', {}).get('text', '')}"
        for log in game_state.get("logs", [])
        if log.get("message") == "LOG_TEXT"
    ]
    if chat_lines:
        lines += ["\nRECENT CHAT:"] + chat_lines

    tactical = compute_tactical_summary(players, my_index, card_names, card_lookup, attack_previews)
    if tactical:
        lines.append(tactical)

    restrictions = []
    if turn == 1:
        restrictions.append("It is Turn 1 — you CANNOT attack this turn and you CANNOT play Supporter cards.")
    if supporter_played_this_turn:
        restrictions.append("Supporter already played — do NOT play another Supporter this turn.")
    if energy_attached_this_turn:
        restrictions.append("Energy already attached this turn — do NOT attach another Energy card.")
    if restrictions:
        lines.append("\nTURN RESTRICTIONS: " + " | ".join(restrictions))

    return "\n".join(lines)


# CardTarget.player is relative to the acting player:
#   BOTTOM_PLAYER (2) = own Pokemon, TOP_PLAYER (1) = opponent's Pokemon
MY_PLAYER_TYPE = 2
OPP_PLAYER_TYPE = 1


def _ask_claude(state_summary, description, tool):
    resp = anthropic_client.messages.create(
        model=ACTIVE_MODEL,
        max_tokens=512,
        system=SYSTEM_PROMPT,
        tools=[tool],
        tool_choice={"type": "any"},
        messages=[{"role": "user", "content": f"{state_summary}\n\n{description}"}],
    )
    for block in resp.content:
        if block.type == "tool_use":
            return block.input
    return None

def _ask_claude_action(state_summary, description, tools, max_tokens=1024):
    resp = anthropic_client.messages.create(
        model=ACTIVE_MODEL,
        max_tokens=max_tokens,
        system=SYSTEM_PROMPT,
        tools=tools,
        tool_choice={"type": "any"},
        messages=[{"role": "user", "content": f"{state_summary}\n\n{description}"}],
    )
    for block in resp.content:
        if block.type == "tool_use":
            return block.name, block.input
    return "pass_turn", {"reason": "No tool use returned"}

# Swap these two functions to change AI provider
def _ask_AI(state_summary, description, tool):
    return _ask_claude(state_summary, description, tool)

def _ask_AI_action(state_summary, description, tools, max_tokens=1024):
    return _ask_claude_action(state_summary, description, tools, max_tokens)


def generate_turn_plan(state_prompt: str) -> str | None:
    """Generate a strategic plan for the full turn. Called once at turn start."""
    result = _ask_AI(
        state_prompt,
        (
            "TURN PLANNING: Before taking any actions, plan your entire turn. "
            "Think through: (1) play draw/search effects first for more information, "
            "(2) evolve Pokemon before attaching energy or attacking, "
            "(3) choose the best energy attachment target based on your win condition, "
            "(4) whether you can KO the opponent this turn (check TACTICAL SUMMARY). "
            "Output a concise ordered action plan."
        ),
        {
            "name": "turn_plan",
            "description": "Your strategic plan for this turn.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "situation": {
                        "type": "string",
                        "description": "1-2 sentences: board assessment, who's ahead, immediate threats and opportunities",
                    },
                    "steps": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Ordered list of concrete actions for this turn. "
                            "E.g. ['Play Professor's Research to draw 7', "
                            "'Play Rare Candy to evolve bench Charmander into Charizard ex', "
                            "'Attach Fire Energy to Charizard ex', "
                            "'Attack with Burning Darkness for the KO']"
                        ),
                    },
                },
                "required": ["situation", "steps"],
            },
        },
    )
    if not result or not result.get("steps"):
        return None
    situation = result.get("situation", "")
    steps = result.get("steps", [])
    lines = ["=== TURN PLAN (follow this sequence, adjust if a step is unavailable) ==="]
    if situation:
        lines.append(f"Situation: {situation}")
    lines += [f"  {i + 1}. {s}" for i, s in enumerate(steps)]
    lines.append("=== END PLAN ===")
    return "\n".join(lines)

UNANSWERABLE = object()  # returned for prompt types we have no handler for; bot.py concedes instead of retrying


def _target_key(t):
    # The server resolves any player other than TOP (1) to the acting player's own side.
    return (1 if t.get("player") == OPP_PLAYER_TYPE else MY_PLAYER_TYPE, t.get("slot"), t.get("index"))


def _board_targets(players, my_index, player_type, slots, card_names, card_lookup):
    """Pokemon the prompt may touch, as CardTargets relative to the acting player."""
    sides = []
    if player_type in (0, MY_PLAYER_TYPE):
        sides.append((MY_PLAYER_TYPE, "Your", players[my_index]))
    if player_type in (0, OPP_PLAYER_TYPE):
        sides.append((OPP_PLAYER_TYPE, "Opponent", players[1 - my_index]))
    targets = []
    for side_type, label, side in sides:
        spots = []
        if 1 in slots:
            spots.append((1, 0, "Active", side.get("active")))
        if 2 in slots:
            spots.extend((2, i, f"Bench [{i}]", b) for i, b in enumerate(side.get("bench", [])))
        for slot, index, where, poke in spots:
            if not poke or not poke.get("cards"):
                continue
            info = describe_pokemon_slot(poke, card_names, card_lookup)
            targets.append({
                "player": side_type, "slot": slot, "index": index, "poke": poke,
                "desc": f"{label} {where}: {info['name'] if info else 'Unknown'}",
            })
    for t in targets:
        t["key"] = _target_key(t)
    return targets


def _cardtarget(t):
    return {"player": t["player"], "slot": t["slot"], "index": t["index"]}


def _ask_indices_prompt(state_summary, text, name, fields):
    props = {k: {"type": "array", "items": {"type": "integer"}, "description": d} for k, d in fields.items()}
    result = _ask_AI(state_summary, text, {
        "name": name,
        "description": text.splitlines()[0],
        "input_schema": {"type": "object", "properties": props, "required": list(props)},
    })
    return result if isinstance(result, dict) else {}


def _answer_damage_transfer(prompt, players, my_index, card_names, card_lookup, state_summary, message):
    opts = prompt.get("options") or {}
    unit = opts.get("damageMultiple") or 10
    targets = _board_targets(players, my_index, prompt.get("playerType", 0), prompt.get("slots", [1, 2]), card_names, card_lookup)
    blocked_from = {_target_key(b) for b in opts.get("blockedFrom", [])}
    blocked_to = {_target_key(b) for b in opts.get("blockedTo", [])}
    caps = {_target_key(e["target"]): e["damage"] for e in prompt.get("maxAllowedDamage", [])}
    sources = [i for i, t in enumerate(targets) if t["key"] not in blocked_from and t["poke"].get("damage", 0) >= unit]
    dests = [i for i, t in enumerate(targets) if t["key"] not in blocked_to]
    min_n = opts.get("min") or 0
    max_n = opts.get("max")
    if not sources or not dests:
        return None if opts.get("allowCancel", True) else []

    counters_left = {i: targets[i]["poke"]["damage"] // unit for i in sources}
    room = {j: (caps[targets[j]["key"]] - targets[j]["poke"].get("damage", 0)) // unit if targets[j]["key"] in caps else 999 for j in dests}
    one_source = opts.get("singleSourceTarget")
    one_dest = opts.get("sameTarget") or opts.get("singleDestinationTarget")
    out = []

    def add(i, j, allow_same=False):
        if (i == j and not allow_same) or i not in counters_left or j not in room or counters_left[i] < 1 or room[j] < 1:
            return False
        if max_n is not None and len(out) >= max_n:
            return False
        if (one_source and out and out[0][0] != i) or (one_dest and out and out[0][1] != j):
            return False
        counters_left[i] -= 1
        room[j] -= 1
        out.append((i, j))
        return True

    src_str = "\n".join(f"  [{i}] {targets[i]['desc']} ({counters_left[i]} counters)" for i in sources)
    dst_str = "\n".join(f"  [{j}] {targets[j]['desc']} ({targets[j]['poke'].get('damage', 0)} damage)" for j in dests)
    limits = f"Move {min_n}-{max_n if max_n is not None else 'any number of'} damage counters ({unit} damage each)."
    if one_source:
        limits += " All counters must come from one Pokemon."
    if one_dest:
        limits += " All counters must go to one Pokemon."
    result = _ask_indices_prompt(
        state_summary,
        f"{message}\n{limits}\nSources:\n{src_str}\nDestinations:\n{dst_str}\n"
        "Return parallel lists: for each counter, its source index and its destination index.",
        "move_damage_counters",
        {"sources": "Source index for each counter", "destinations": "Destination index for each counter"},
    )
    for i, j in zip(result.get("sources", []), result.get("destinations", [])):
        if isinstance(i, int) and isinstance(j, int):
            add(i, j)
    for _ in range(min_n - len(out)):
        # With one Pokemon on the board a same-target move is the only answer the server accepts.
        if not any(add(i, j, same) for same in (False, True) for i in sources for j in dests):
            break
    return [{"from": _cardtarget(targets[i]), "to": _cardtarget(targets[j])} for i, j in out]


def _matches_filter(info, prompt_filter) -> bool:
    """Whether the server lets a prompt with this filter take the card (port of matchesPromptFilter in ptcg-server)."""
    for key, wanted in (prompt_filter or {}).items():
        if key in ("cardType", "tags"):
            field = "provides" if key == "cardType" and info.get("superType") == 3 else key
            have = info.get(field) or []
            if not set(wanted if isinstance(wanted, list) else [wanted]) <= set(have if isinstance(have, list) else [have]):
                return False
        elif info.get(key) != wanted:
            return False
    return True


def _energy_choices(prompt, players, my_index, card_names, card_lookup):
    """Attached energy the prompt may take. index is the position in the Pokemon's `cards` list, which is what the server decodes."""
    opts = prompt.get("options") or {}
    targets = _board_targets(players, my_index, prompt.get("playerType", 0), prompt.get("slots", [1, 2]), card_names, card_lookup)
    blocked_from = {_target_key(b) for b in opts.get("blockedFrom", [])}
    blocked_map = {_target_key(m["source"]): set(m.get("blocked", [])) for m in opts.get("blockedMap", [])}
    flt = prompt.get("filter") or {}
    choices = []
    for ti, t in enumerate(targets):
        if t["key"] in blocked_from:
            continue
        for ci, cid in enumerate(t["poke"]["cards"]):
            name = get_card_name(cid, card_names)
            info = card_lookup.get(name, {})
            if info.get("superType") != 3 or ci in blocked_map.get(t["key"], ()):
                continue
            if not _matches_filter(info, flt):
                continue
            choices.append({"target": ti, "card_index": ci, "desc": f"{name} on {t['desc']}"})
    return targets, choices


def _answer_discard_energy(prompt, players, my_index, card_names, card_lookup, state_summary, message):
    opts = prompt.get("options") or {}
    targets, choices = _energy_choices(prompt, players, my_index, card_names, card_lookup)
    min_n = opts.get("min") or 0
    max_n = opts.get("max")
    if not choices:
        return None if opts.get("allowCancel", True) else []
    cap = len(choices) if max_n is None else min(max_n, len(choices))
    result = _ask_indices_prompt(
        state_summary,
        f"{message}\nDiscard {min_n}-{cap} energy:\n" + "\n".join(f"  [{i}] {c['desc']}" for i, c in enumerate(choices)),
        "discard_energy",
        {"indices": "Indices of the energy to discard"},
    )
    picked = []
    for i in result.get("indices", []):
        if isinstance(i, int) and 0 <= i < len(choices) and i not in picked:
            picked.append(i)
    picked = picked[:cap]
    picked += [i for i in range(len(choices)) if i not in picked][:max(0, min_n - len(picked))]
    return [{"from": _cardtarget(targets[choices[i]["target"]]), "index": choices[i]["card_index"]} for i in picked]


def _answer_move_energy(prompt, players, my_index, card_names, card_lookup, state_summary, message):
    opts = prompt.get("options") or {}
    targets, choices = _energy_choices(prompt, players, my_index, card_names, card_lookup)
    blocked_to = {_target_key(b) for b in opts.get("blockedTo", [])}
    dests = [j for j, t in enumerate(targets) if t["key"] not in blocked_to]
    min_n = opts.get("min") or 0
    max_n = opts.get("max")
    if not choices or not dests:
        return None if opts.get("allowCancel", True) else []
    used = set()
    out = []

    def add(i, j):
        if i in used or j not in dests or targets[j] is targets[choices[i]["target"]]:
            return False
        if max_n is not None and len(out) >= max_n:
            return False
        used.add(i)
        out.append((i, j))
        return True

    result = _ask_indices_prompt(
        state_summary,
        f"{message}\nMove {min_n}-{max_n if max_n is not None else len(choices)} energy.\nEnergy:\n"
        + "\n".join(f"  [{i}] {c['desc']}" for i, c in enumerate(choices))
        + "\nDestinations:\n" + "\n".join(f"  [{j}] {targets[j]['desc']}" for j in dests)
        + "\nReturn parallel lists: for each energy you move, its index and its destination index.",
        "move_energy",
        {"energy": "Energy index for each move", "destinations": "Destination index for each move"},
    )
    for i, j in zip(result.get("energy", []), result.get("destinations", [])):
        if isinstance(i, int) and isinstance(j, int) and 0 <= i < len(choices):
            add(i, j)
    for _ in range(min_n - len(out)):
        if not any(add(i, j) for i in range(len(choices)) for j in dests):
            break
    return [
        {"from": _cardtarget(targets[choices[i]["target"]]), "to": _cardtarget(targets[j]), "index": choices[i]["card_index"]}
        for i, j in out
    ]


def _answer_order_cards(prompt, card_names, state_summary, message):
    cards = prompt.get("cards", {}).get("cards", [])
    names = [c.get("name", "?") if isinstance(c, dict) else get_card_name(c, card_names) for c in cards]
    result = _ask_indices_prompt(
        state_summary,
        f"{message}\nPut these cards in order:\n" + "\n".join(f"  [{i}] {n}" for i, n in enumerate(names)),
        "order_cards",
        {"order": f"Every index 0 to {len(names) - 1} exactly once, in the order you want"},
    )
    order = []
    for i in result.get("order", []):
        if isinstance(i, int) and 0 <= i < len(names) and i not in order:
            order.append(i)
    return order + [i for i in range(len(names)) if i not in order]



# Many prompt types
# Show mulligan, show cards, select, selectOption, confirm cards, choose cards, choose pokemon
# Should also add attach energy
def get_ai_prompt_response(prompt, players, game_state, my_index, card_names, card_lookup, last_rejection=None, prompt_fail_count=0, source=None):
    ptype = prompt.get("type", "")
    message = prompt.get("message", "Make a choice.")
    if source:
        message = f"This question comes from {source}\nFollow that card text when you answer.\n\n{message}"
    if last_rejection:
        message = f"PREVIOUS ANSWER REJECTED — {explain_rejection(last_rejection)}\nYou must choose differently.\n\n{message}"
    opts = prompt.get("options", {})
    state_summary = build_state_prompt(players, game_state, my_index, card_names, card_lookup)

    if ptype == "Confirm":
        result = _ask_AI(
            state_summary,
            f"You are being asked to confirm: {message}\nShould you say yes?",
            {
                "name": "confirm",
                "description": "Answer yes or no.",
                "input_schema": {
                    "type": "object",
                    "properties": {"answer": {"type": "boolean", "description": "true=yes, false=no"}},
                    "required": ["answer"],
                },
            },
        )
        return result["answer"] if result else False

    elif ptype == "SelectOption":
        print(f"Prompt options: {opts}")
        values = prompt.get("values", [])
        options_str = "\n".join(f"  [{i}] {v}" for i, v in enumerate(values))
        result = _ask_AI(
            state_summary,
            f"{message}\nOptions:\n{options_str}",
            {
                "name": "select_option",
                "description": "Pick one option by index.",
                "input_schema": {
                    "type": "object",
                    "properties": {"index": {"type": "integer", "description": f"0 to {max(0, len(values)-1)}"}},
                    "required": ["index"],
                },
            },
        )
        return result["index"] if result else 0

    elif ptype == "Choose cards":
        cards_data = prompt.get("cards", {}).get("cards", [])
        min_count = opts.get("min", 0)
        max_count = opts.get("max", 1)
        max_basics = opts.get("maxBasics")      # None = no limit
        max_evolutions = opts.get("maxEvolutions")  # None = no limit

        # Exclude blocked indices (server marks these as unselectable).
        blocked = set(opts.get("blocked", []))
        eligible = []
        for i, card_id in enumerate(cards_data):
            if i in blocked:
                continue
            name = get_card_name(card_id, card_names)
            info = card_lookup.get(name)
            if info is not None and not _matches_filter(info, prompt.get("filter")):
                continue
            eligible.append((i, name, info))

        print(f"[prompt] Choose cards: {len(eligible)} eligible of {len(cards_data)}, min={min_count} max={max_count}")

        if not eligible:
            return []

        if prompt_fail_count >= 2 and min_count == 0:
            print(f"[prompt] Choose cards: {prompt_fail_count} consecutive rejections, min=0 — sending empty selection as fallback")
            return []

        # Returns the stage string used for labels AND for constraint enforcement.
        # "Basic", "Stage1", "Stage2" — both Stage1 and Stage2 count as evolutions.
        def _card_kind(info):
            if info is None:
                return ""
            return STAGE_NAMES.get(info.get("stage"), "")

        card_lines = []
        for j, (_, name, info) in enumerate(eligible):
            card_lines.append(f"  [{j}] {name} [{card_type_label(info)}]")
        cards_str = "\n".join(card_lines)

        # Dump all opts except `blocked` (already applied above as the eligible filter).
        opts_for_claude = {k: v for k, v in opts.items() if k != "blocked"}
        constraint_str = f"Server constraints (you MUST respect ALL of these): {_json.dumps(opts_for_claude)}"

        result = _ask_AI(
            state_summary,
            f"{message}\nEligible cards (blocked indices already removed):\n{cards_str}\n{constraint_str}",
            {
                "name": "choose_cards",
                "description": f"Choose {min_count}-{max_count} cards by eligible-list index. Obey all server constraints.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "indices": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": f"Indices into the eligible list above (0 to {max(0, len(eligible)-1)}). Must satisfy all constraints in opts.",
                        }
                    },
                    "required": ["indices"],
                },
            },
        )
        ai_indices = result.get("indices", []) if isinstance(result, dict) else list(range(min(min_count, len(eligible))))

        # Safety net: enforce maxBasics/maxEvolutions even if Claude ignored them.
        validated = []
        basics_used = 0
        evos_used = 0
        for j in ai_indices:
            if j >= len(eligible) or len(validated) >= max_count:
                continue
            _, _, info = eligible[j]
            kind = _card_kind(info)
            if kind == "Basic":
                if max_basics is not None and basics_used >= max_basics:
                    continue
                basics_used += 1
            elif kind in ("Stage1", "Stage2"):
                if max_evolutions is not None and evos_used >= max_evolutions:
                    continue
                evos_used += 1
            validated.append(j)

        # No-mixing rule: server rejects Basic+Evolution mix when maxBasics/maxEvolutions set without maxStage1/maxStage2
        max_stage1 = opts.get("maxStage1")
        max_stage2 = opts.get("maxStage2")
        if (max_basics is not None or max_evolutions is not None) and max_stage1 is None and max_stage2 is None:
            has_basics = any(_card_kind(eligible[j][2]) == "Basic" for j in validated)
            has_evos = any(_card_kind(eligible[j][2]) in ("Stage1", "Stage2") for j in validated)
            if has_basics and has_evos:
                evo_picks = [j for j in validated if _card_kind(eligible[j][2]) in ("Stage1", "Stage2")]
                validated = evo_picks  # keep evolutions, drop basics

        print(f"[prompt] AI chose eligible indices {ai_indices} → validated {validated} → original indices {[eligible[j][0] for j in validated]}")
        return [eligible[j][0] for j in validated]

    elif ptype == "Choose pokemon":
        print(f"Prompt pokemon options: {opts}")
        blocked = {_target_key(b) for b in opts.get("blocked", [])}
        targets = [
            t for t in _board_targets(players, my_index, prompt.get("playerType", 0), prompt.get("slots", [1, 2]), card_names, card_lookup)
            if t["key"] not in blocked
        ]
        targets_str = "\n".join(f"  [{i}] {t['desc']}" for i, t in enumerate(targets))
        min_count = opts.get("min", 1)
        max_count = opts.get("max", 1)
        result = _ask_AI(
            state_summary,
            f"{message}\nAvailable Pokemon:\n{targets_str}\nChoose {min_count}-{max_count}.",
            {
                "name": "choose_pokemon",
                "description": f"Choose {min_count}-{max_count} Pokemon by index.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "indices": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": "Indices from the list above",
                        }
                    },
                    "required": ["indices"],
                },
            },
        )
        picked = result.get("indices", []) if isinstance(result, dict) else []
        chosen = list(dict.fromkeys(i for i in picked if i in range(len(targets))))[:max_count]
        chosen += [i for i in range(len(targets)) if i not in chosen][:max(0, min_count - len(chosen))]
        return [_cardtarget(targets[i]) for i in chosen]

    elif ptype == "Choose energy":
        print(f"Prompt energy options: {opts}")
        energy_data = prompt.get("energy", [])
        energy_str = "\n".join(
            f"  [{i}] {get_card_name(e.get('card', 0), card_names)} provides {e.get('provides', [])}"
            for i, e in enumerate(energy_data)
        )
        min_count = opts.get("min", 1)
        max_count = opts.get("max", 1)
        result = _ask_AI(
            state_summary,
            f"{message}\nAvailable energy:\n{energy_str}\nChoose {min_count}-{max_count}.",
            {
                "name": "choose_energy",
                "description": "Choose energy by index.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "indices": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": "Energy indices to select",
                        }
                    },
                    "required": ["indices"],
                },
            },
        )
        indices = result["indices"] if result else list(range(min_count))
        return indices[:max_count]

    elif ptype == "Choose attack":
        print(f"Prompt attack options: {opts}")
        cards_data = prompt.get("cards", {}).get("cards", [])
        attack_options = []
        for ci, card_id in enumerate(cards_data):
            name = get_card_name(card_id, card_names)
            info = card_lookup.get(name, {})
            for atk in info.get("attacks", []):
                attack_options.append({"card_index": ci, "attack": atk["name"], "desc": f"{name} — {atk['name']}"})
        atk_str = "\n".join(f"  [{i}] {a['desc']}" for i, a in enumerate(attack_options))
        result = _ask_AI(
            state_summary,
            f"{message}\nAvailable attacks:\n{atk_str}",
            {
                "name": "choose_attack",
                "description": "Choose an attack by index.",
                "input_schema": {
                    "type": "object",
                    "properties": {"index": {"type": "integer", "description": "Attack option index"}},
                    "required": ["index"],
                },
            },
        )
        idx = result["index"] if result else 0
        if idx < len(attack_options):
            chosen = attack_options[idx]
            return {"index": chosen["card_index"], "attack": chosen["attack"]}
        return None

    elif ptype == "Select":
        return 0  # first option = draw max cards (options sorted high→low)

    elif ptype == "Shuffle prizes":
        prizes = players[my_index].get("prizes", [])
        return list(range(len(prizes)))

    # Long ass function that allows AI to put damage counters on benched pokemon
    # the if 1 means active, if 2 means benched for if you can put counters on active/bench
    elif ptype == "Put damage":
        total_damage = prompt.get("damage", 0)
        max_allowed = prompt.get("maxAllowedDamage", [])
        target_player_type = prompt.get("playerType", OPP_PLAYER_TYPE)
        valid_slots = set(prompt.get("slots", [2]))
        blocked_targets = (prompt.get("options") or {}).get("blocked", [])

        max_by_target = {}
        for entry in max_allowed:
            t = entry.get("target", {})
            key = (t.get("player"), t.get("slot"), t.get("index"))
            max_by_target[key] = entry.get("damage", total_damage)

        blocked_set = {(b.get("player"), b.get("slot"), b.get("index")) for b in blocked_targets}
        target_player_state = players[my_index] if target_player_type == MY_PLAYER_TYPE else players[1 - my_index]

        targets = []
        if 1 in valid_slots and target_player_state.get("active", {}).get("cards"):
            key = (target_player_type, 1, 0)
            if key not in blocked_set:
                max_dmg = max_by_target.get(key, total_damage)
                slot_info = describe_pokemon_slot(target_player_state["active"], card_names, card_lookup)
                name = slot_info["name"] if slot_info else "Active"
                hp_left = max(0, _parse_damage(slot_info.get("hp", 0)) - target_player_state["active"].get("damage", 0))
                targets.append({"player": target_player_type, "slot": 1, "index": 0, "max": max_dmg, "name": name, "hp_left": hp_left})

        if 2 in valid_slots:
            for bi, b in enumerate(target_player_state.get("bench", [])):
                if b.get("cards"):
                    key = (target_player_type, 2, bi)
                    if key not in blocked_set:
                        max_dmg = max_by_target.get(key, total_damage)
                        slot_info = describe_pokemon_slot(b, card_names, card_lookup)
                        name = slot_info["name"] if slot_info else f"Bench {bi}"
                        hp_left = max(0, _parse_damage(slot_info.get("hp", 0)) - b.get("damage", 0))
                        targets.append({"player": target_player_type, "slot": 2, "index": bi, "max": max_dmg, "name": name, "hp_left": hp_left})

        if not targets:
            allow_cancel = (prompt.get("options") or {}).get("allowCancel", True)
            return None if allow_cancel else []

        targets_str = "\n".join(
            f"  [{i}] {t['name']} (max {t['max']} dmg here, {t['hp_left']} HP remaining)"
            for i, t in enumerate(targets)
        )
        result = _ask_AI(
            state_summary,
            f"{message}\nDistribute exactly {total_damage} damage across:\n{targets_str}\n"
            f"Prioritize targets you can KO. Return damage_amounts (0 = skip target). Must sum to {total_damage}.",
            {
                "name": "put_damage",
                "description": f"Distribute {total_damage} damage across {len(targets)} target(s).",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "damage_amounts": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": f"One value per target [0..{len(targets)-1}]. Sum must equal {total_damage}. Each value <= target's max.",
                        }
                    },
                    "required": ["damage_amounts"],
                },
            },
        )

        amounts = list(result.get("damage_amounts", [])) if result else []
        amounts = (amounts + [0] * len(targets))[:len(targets)]
        for i in range(len(amounts)):
            amounts[i] = max(0, min(amounts[i], targets[i]["max"]))

        # Change damage so it sums to total_damage in case AI does bad math
        # Adds/removes damage from targets (in listed order) until diff is 0
        diff = total_damage - sum(amounts)
        if diff != 0:
            for i in range(len(targets)):
                room = targets[i]["max"] - amounts[i]
                adj = max(-amounts[i], min(diff, room))
                amounts[i] += adj
                diff -= adj
                if diff == 0:
                    break

        return [
            {"target": {"player": t["player"], "slot": t["slot"], "index": t["index"]}, "damage": amounts[i]}
            for i, t in enumerate(targets)
            if amounts[i] > 0
        ]

    elif ptype == "Attach energy":
        # cardList is the TypeScript property name — serializes to prompt["cardList"]["cards"]
        card_list_cards = prompt.get("cardList", {}).get("cards", [])
        opts = prompt.get("options", {})
        blocked = set(opts.get("blocked", []))
        attach_max = opts.get("max", 1)
        attach_min = opts.get("min", 0)

        # Find indices of actual energy cards in the cardList that are not blocked.
        # prompt["cardList"]["cards"] contains full Card objects (dicts), not integer IDs.
        valid_energy_indices = []
        energy_names_by_idx = {}
        for i, c in enumerate(card_list_cards):
            if i in blocked:
                continue
            if isinstance(c, dict):
                # Full card object — check superType directly
                is_energy = c.get("superType") == 3
                cname = c.get("fullName") or c.get("name", "")
            elif isinstance(c, int) and c < len(card_names):
                cname = card_names[c]
                cinfo = card_lookup.get(cname, {})
                is_energy = cinfo.get("superType") == 3
            else:
                continue
            if is_energy:
                valid_energy_indices.append(i)
                energy_names_by_idx[i] = cname

        # If no valid energy found, send empty list (valid when min=0) or [0] as last resort
        if not valid_energy_indices:
            return [] if attach_min == 0 else [{"to": {"player": MY_PLAYER_TYPE, "slot": 2, "index": 0}, "index": 0}]

        # Only attach up to what the prompt allows
        energies_to_attach = valid_energy_indices[:attach_max]

        me = players[my_index]

        targets = []
        if me.get("active", {}).get("cards"):
            slot_info = describe_pokemon_slot(me.get("active"), card_names, card_lookup)
            name = slot_info["name"] if slot_info else get_card_name(me["active"]["cards"][0], card_names)
            info = card_lookup.get(name, {})
            min_cost = min((len(a.get("cost", [])) for a in info.get("attacks", [])), default=99)
            cur_e = len(slot_info["energies"]) if slot_info else 0
            targets.append({"desc": f"Your Active: {name} ({cur_e} energy, cheapest attack needs {min_cost})", "player": MY_PLAYER_TYPE, "slot": 1, "index": 0})
        for bi, b in enumerate(me.get("bench", [])):
            if b.get("cards"):
                slot_info = describe_pokemon_slot(b, card_names, card_lookup)
                name = slot_info["name"] if slot_info else get_card_name(b["cards"][0], card_names)
                info = card_lookup.get(name, {})
                min_cost = min((len(a.get("cost", [])) for a in info.get("attacks", [])), default=99)
                cur_e = len(slot_info["energies"]) if slot_info else 0
                targets.append({"desc": f"Your Bench [{bi}]: {name} ({cur_e} energy, cheapest attack needs {min_cost})", "player": MY_PLAYER_TYPE, "slot": 2, "index": bi})

        if not targets:
            return [{"to": {"player": MY_PLAYER_TYPE, "slot": 1, "index": 0}, "index": ei} for ei in energies_to_attach]

        energy_str = ", ".join(f"[{i}] {energy_names_by_idx[i]}" for i in energies_to_attach)
        targets_str = "\n".join(f"  [{i}] {t['desc']}" for i, t in enumerate(targets))
        n = len(energies_to_attach)

        result = _ask_AI(
            state_summary,
            f"{message}\nYou must assign {n} energ{'y' if n==1 else 'ies'} to Pokemon.\n"
            f"Energy cards to assign (cardList indices): {energy_str}\n"
            f"Pokemon you can attach to:\n{targets_str}\n"
            f"Return a target_index for each energy in order. Distribute strategically based on your win plan.",
            {
                "name": "attach_energy",
                "description": f"Assign {n} energ{'y' if n==1 else 'ies'} to Pokemon targets.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "assignments": {
                            "type": "array",
                            "description": f"List of {n} target indices (0 to {len(targets)-1}), one per energy in order.",
                            "items": {"type": "integer"},
                            "minItems": n,
                            "maxItems": n,
                        },
                    },
                    "required": ["assignments"],
                },
            },
        )

        raw_assignments = (result.get("assignments") or []) if result else []
        # Pad/trim to exactly the number of energies, clamp each to valid target range
        assignments_out = []
        for idx, ei in enumerate(energies_to_attach):
            ti = raw_assignments[idx] if idx < len(raw_assignments) else 0
            ti = max(0, min(ti, len(targets) - 1))
            t = targets[ti]
            assignments_out.append({"to": {"player": t["player"], "slot": t["slot"], "index": t["index"]}, "index": ei})
        return assignments_out

    elif ptype in ("Remove damage", "Move damage"):
        return _answer_damage_transfer(prompt, players, my_index, card_names, card_lookup, state_summary, message)

    elif ptype == "Discard energy":
        return _answer_discard_energy(prompt, players, my_index, card_names, card_lookup, state_summary, message)

    elif ptype == "Move energy":
        return _answer_move_energy(prompt, players, my_index, card_names, card_lookup, state_summary, message)

    elif ptype == "Order cards":
        return _answer_order_cards(prompt, card_names, state_summary, message)

    print(f"[prompt] Unknown type '{ptype}', cannot answer")
    return UNANSWERABLE


def get_ai_action(players, game_state, my_index, card_names, card_lookup, actions_taken=0, last_rejection=None, chat_sent_this_turn=False, supporter_played_this_turn=False, energy_attached_this_turn=False, turn_plan_text=None, rejected_this_turn=None, attack_previews=None):
    state_prompt = build_state_prompt(
        players, game_state, my_index, card_names, card_lookup,
        supporter_played_this_turn=supporter_played_this_turn,
        energy_attached_this_turn=energy_attached_this_turn,
        attack_previews=attack_previews,
    )
    print(f"\n{state_prompt}\n")

    hand_size = len(players[my_index]["hand"]["cards"])
    tools = build_action_tools(hand_size)

    print(f"Actions taken this turn: {actions_taken}.")

    prompt_parts = []
    if turn_plan_text:
        prompt_parts.append(turn_plan_text)
    if rejected_this_turn and len(rejected_this_turn) > 1:
        rejected_str = "\n".join(f"  - {r}" for r in rejected_this_turn)
        prompt_parts.append(f"REJECTED THIS TURN — do NOT attempt any of these again:\n{rejected_str}")
    elif last_rejection:
        prompt_parts.append(f"LAST ACTION REJECTED: {last_rejection}\nChoose a different action.")
    prompt_parts.append(
        f"Actions taken this turn so far: {actions_taken}.\n"
        "Choose your next action.\n"
        "IMPORTANT: Before attacking or passing, play ALL beneficial cards from your hand — "
        "items, supporters, trainers, Pokémon to bench, energy attachment. "
        "You can take many actions in a single turn. Only attack when ready, and only pass when there is truly nothing left to play. "
        "You are trying to WIN this game."
    )

    action_name, action_input = _ask_AI_action(
        state_prompt,
        "\n\n".join(prompt_parts),
        tools,
    )
    print(f"AI chose: {action_name} {action_input}")
    return action_name, action_input
