"""
bot.py — AI bot that logs into the Twinleaf server and plays Pokemon TCG using agent.py.

Replaces the old MCP.py / auto_monkey.py / mm_monkey.py scripts. Pick how the bot finds a game:

    (default)       Join matchmaking, play one game, then exit. Use --games N to play more.
    --invite        Wait for someone to challenge this account, accept with the chosen deck.
    --game-id N     Rejoin an existing game N, play it out, then exit.

Usage (run from the ai-bridge directory):
    uv run python bot.py -u monkey1 -p monkey1 -d 11
    uv run python bot.py -u monkey2 -p monkey2 -d 12
    uv run python bot.py -u monkey1 -p monkey1 --invite
    uv run python bot.py -u monkey1 -p monkey1 --game-id 42

Decks in the committed database.sq3:
    monkey1: 11 = Dragapult, 13 = Lucario
    monkey2: 12 = Dragapult, 10 = Lucario

Everything printed is also saved to logs/<date>-<time>-<username>.log.

Settings can also come from .env: SERVER_URL, BOT_USERNAME, BOT_PASSWORD, DECK_ID, FORMAT.
"""

import argparse
import base64
import copy
import json
import os
import sys
import traceback
import threading
import time
import engineio
import socketio
import requests
from dotenv import load_dotenv

load_dotenv()

from agent import get_ai_action, get_ai_prompt_response, generate_turn_plan, build_state_prompt, UNANSWERABLE
from prompts.rejection_messages import explain_rejection
from state_patch import apply_patch

parser = argparse.ArgumentParser(description="AI bot that plays Pokemon TCG on a Twinleaf server.")
parser.add_argument("-u", "--username", default=os.environ.get("BOT_USERNAME", "monkey1"), help="Bot account username")
parser.add_argument("-p", "--password", default=os.environ.get("BOT_PASSWORD", "monkey1"), help="Bot account password")
parser.add_argument("-d", "--deck-id", type=int, default=int(os.environ["DECK_ID"]) if os.environ.get("DECK_ID") else None,
                    help="Deck ID to use (defaults to the account's first deck)")
parser.add_argument("--server", default=os.environ.get("SERVER_URL", "http://localhost:8080"), help="Server URL")
parser.add_argument("--format", type=int, default=int(os.environ.get("FORMAT", "1")), help="Matchmaking format (1=STANDARD)")
parser.add_argument("--no-plan", action="store_true", help="Skip the once-per-turn planning call to the model")
parser.add_argument("--games", type=int, default=1, help="How many games to play before exiting (each one costs model calls)")
parser.add_argument("--log-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs"), help="Folder for the saved log")
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--invite", action="store_true", help="Wait for game invitations instead of joining matchmaking")
mode.add_argument("--game-id", type=int, help="Rejoin this existing game, then exit when it ends")
args = parser.parse_args()


class _Tee:
    """Copies everything written to a stream into the log file, flushed at once so a crash loses nothing."""
    def __init__(self, stream, log_file):
        self._stream, self._log_file = stream, log_file

    def write(self, text):
        self._log_file.write(text)
        self._log_file.flush()
        return self._stream.write(text)

    def __getattr__(self, name):
        return getattr(self._stream, name)


os.makedirs(args.log_dir, exist_ok=True)
LOG_PATH = os.path.join(args.log_dir, f"{time.strftime('%Y%m%d-%H%M%S')}-{args.username}.log")
_log_file = open(LOG_PATH, "a", encoding="utf-8")
sys.stdout, sys.stderr = _Tee(sys.stdout, _log_file), _Tee(sys.stderr, _log_file)
print(f"Saving this log to {LOG_PATH}")

SERVER_URL = args.server
USERNAME = args.username
PASSWORD = args.password
FORMAT = args.format
USE_TURN_PLAN = not args.no_plan

PLAYER_TURN_PHASE = 2
GAME_FINISHED_PHASE = 7  # GamePhase.FINISHED (a tie is FINISHED with winner = 3; phase 8 is the turn's draw-card step)
# CardTarget.player is relative to the acting player:
#   BOTTOM_PLAYER (2) = the acting player's own Pokemon
#   TOP_PLAYER    (1) = the opponent's Pokemon
MY_PLAYER_TYPE = 2
OPP_PLAYER_TYPE = 1
SLOT_MAP = {"BOARD": 0, "ACTIVE": 1, "BENCH": 2}
MAX_ACTIONS_PER_TURN = 30
MAX_PROMPT_RETRIES = 5  # rejected answers to one prompt before giving up on it (each retry is a model call)
# Server errors that mean "try again on the next state change", not "this action is invalid"
TRANSIENT_ERRORS = ("ACTION_IN_PROGRESS", "NOT_YOUR_TURN")
REJECTED_HEADER = "The server refused these actions this turn. Do not try one again unless the board has changed so that its reason no longer applies."

# ---------------------------------------------------------
# 1. Login
# ---------------------------------------------------------
resp = requests.post(f"{SERVER_URL}/v1/login", json={"name": USERNAME, "password": PASSWORD})
if not resp.ok or "token" not in resp.json():
    print("Login failed:", resp.json())
    sys.exit(1)

token = resp.json()["token"]
print(f"Logged in as {USERNAME}.")

# ---------------------------------------------------------
# 2. Fetch card data for attack/HP lookups
# ---------------------------------------------------------
card_lookup = {}  # fullName -> card dict

try:
    r = requests.get(f"{SERVER_URL}/v1/cards/all", headers={"Auth-Token": token})
    if r.ok:
        data = r.json()
        cards_list = data.get("cardsInfo", {}).get("cards", []) if isinstance(data, dict) else data
        for c in cards_list:
            key = c.get("fullName") or c.get("name", "")
            if "_trainerType" in c:  # the engine serializes the private field behind its trainerType getter
                c["trainerType"] = c["_trainerType"]
            if key:
                card_lookup[key] = c
        print(f"Loaded {len(card_lookup)} cards.")
    else:
        print(f"Card data unavailable ({r.status_code}), AI will use general knowledge.")
except Exception as e:
    print(f"Card data fetch error: {e}")

# ---------------------------------------------------------
# 3. Fetch deck (used for matchmaking and accepting invites)
# ---------------------------------------------------------
bot_deck = []
deck_id = None
try:
    r = requests.get(f"{SERVER_URL}/v1/decks/list", headers={"Auth-Token": token})
    if r.ok:
        decks = r.json().get("decks", [])
        if not decks:
            print(f"No decks found for {USERNAME}. Please create a deck in the UI first.")
            sys.exit(1)
        deck_obj = next((d for d in decks if d.get("id") == args.deck_id), decks[0])
        if args.deck_id is not None and deck_obj.get("id") != args.deck_id:
            print(f"Deck {args.deck_id} not found for {USERNAME}, using first deck instead.")
        deck_id = deck_obj.get("id")
        raw_cards = deck_obj.get("cards", "[]")
        bot_deck = json.loads(raw_cards) if isinstance(raw_cards, str) else raw_cards
        print(f"Using deck: {deck_obj.get('name', 'Unknown')} (id={deck_id}, {len(bot_deck)} cards)")
    else:
        print(f"Failed to fetch decks ({r.status_code}).")
        sys.exit(1)
except Exception as e:
    print(f"Deck fetch error: {e}")
    sys.exit(1)

# ---------------------------------------------------------
# 4. Game state (reset between games)
# ---------------------------------------------------------
GAME_ID = None
actions_this_turn = 0
last_turn_number = -1
turn_passed = False
attack_committed = False
chat_sent_this_turn = False
supporter_played_this_turn = False
energy_attached_this_turn = False
last_sent_prompt_id = None
last_rejection = None
rejected_this_turn = [REJECTED_HEADER]
failed_this_turn = []            # actions the server accepted but whose effect then failed; kept until the turn ends
last_action = None               # (short description, card or ability text) of the newest action sent this turn
games_played = 0
last_prompt_rejection = None
last_rejected_prompt_id = None
_current_context = None
_current_turn_plan = None
_waiting_for_prompt_ack = False  # True after sending resolvePrompt, until ack fires
prompt_fail_count = 0            # consecutive rejections of the current prompt

# The newest [players, state] for GAME_ID, kept current by every stateChange (full or diff).
# _state_version counts updates; the worker thread acts on the newest one.
_latest_state = None
_state_version = 0
_state_changed = threading.Condition()


def _reset_game_state():
    global actions_this_turn, last_turn_number, turn_passed, attack_committed
    global chat_sent_this_turn, supporter_played_this_turn, energy_attached_this_turn
    global last_sent_prompt_id, last_rejection, rejected_this_turn, last_prompt_rejection, last_rejected_prompt_id
    global _current_context, _current_turn_plan, _waiting_for_prompt_ack, prompt_fail_count, failed_this_turn, last_action
    failed_this_turn = []
    last_action = None
    actions_this_turn = 0
    last_turn_number = -1
    turn_passed = False
    attack_committed = False
    chat_sent_this_turn = False
    supporter_played_this_turn = False
    energy_attached_this_turn = False
    last_sent_prompt_id = None
    last_rejection = None
    rejected_this_turn = [REJECTED_HEADER]
    last_prompt_rejection = None
    last_rejected_prompt_id = None
    _current_context = None
    _current_turn_plan = None
    _waiting_for_prompt_ack = False
    prompt_fail_count = 0


# ---------------------------------------------------------
# 5. Prompt resolver
# ---------------------------------------------------------
# Prompts resolved automatically:
# - "Alert", "Coin flip", "WaitPrompt", "Show ..." / "Confirm cards" = just acknowledge
# - "Invite player" = accept with our deck
# - "Choose prize" = pick the first prize(s)
# - "Shuffle deck" = shuffle all cards in deck
# - Everything else is sent to the AI
def resolve_prompt(prompt, players, game_state, my_index, card_names, card_lookup, last_rejection=None, prompt_fail_count=0, source=None):
    ptype = prompt.get("type", "")

    if ptype in ("Alert", "Coin flip", "WaitPrompt", "Show mulligan", "Show cards", "Confirm cards"):
        return True

    if ptype == "Invite player":
        print("[prompt] Accepting game invitation with deck.")
        return bot_deck

    if ptype == "Choose prize":
        # Indices point into the non-empty prize slots; the server wants exactly
        # min(count, prizes left), e.g. 1 when taking 2 prizes with 1 left.
        opts = prompt.get("options", {})
        count = opts.get("count", opts.get("max", opts.get("min", 1)))
        target = players[1 - my_index] if opts.get("useOpponentPrizes") else players[my_index]
        prizes_left = sum(1 for p in target.get("prizes", []) if p.get("cards"))
        return list(range(min(count, prizes_left)))

    if ptype == "Shuffle deck":
        deck_cards = players[my_index].get("deck", {}).get("cards", [])
        return list(range(len(deck_cards)))

    return get_ai_prompt_response(prompt, players, game_state, my_index, card_names, card_lookup, last_rejection=last_rejection, prompt_fail_count=prompt_fail_count, source=source)


def _is_rejection(ack_data):
    if ack_data is None or ack_data is True:
        return False
    if isinstance(ack_data, dict) and ack_data.get("message") == "ok":
        return False
    return True


def _emit_sync(event_name, data, timeout=10):
    """Emit a socket.io event and block until the server ack arrives."""
    result = [None]
    done = threading.Event()

    def ack(ack_data=None, *_):
        result[0] = ack_data
        done.set()

    sio.emit(event_name, data, callback=ack)
    if not done.wait(timeout=timeout):
        print(f"[emit_sync] TIMEOUT waiting for ack on {event_name}")
        return {"message": "error", "data": "TIMEOUT"}
    return result[0]


def _ask_simulator(event_name):
    """Ask the server what would happen if I acted right now (see preview-attacks.ts in ptcg-server)."""
    ack = _emit_sync(event_name, {"gameId": GAME_ID})
    if _is_rejection(ack):
        print(f"[preview] no answer to {event_name}: {ack}")
        return None
    return ack.get("data") if isinstance(ack, dict) else None


# ---------------------------------------------------------
# 6. Action dispatcher
# ---------------------------------------------------------
def _handle_rejection(description, ack_data):
    """Record a rejected action so the AI won't repeat it. Returns 'wait' or 'retry'."""
    global last_rejection
    error = ack_data.get("data", ack_data) if isinstance(ack_data, dict) else ack_data
    reason = f"{description} rejected: {error}"
    print(f"[action] REJECTED {reason}")
    if error in TRANSIENT_ERRORS:
        return "wait"
    explained = f"{description} rejected: {explain_rejection(error)}"
    if explained not in rejected_this_turn:
        rejected_this_turn.append(explained)
    last_rejection = explained
    return "retry"


def _record_accepted_action():
    global actions_this_turn
    actions_this_turn += 1


def _describe_action(name, params, me, card_names):
    """(short description, card text) of an action, to explain the questions and errors it leads to."""
    where = f"{params.get('target_slot', 'ACTIVE')} {params.get('bench_index', '')}".strip()
    if name == "play_card":
        hand, i = me["hand"]["cards"], params.get("hand_index", 0)
        card = card_names[hand[i]] if i in range(len(hand)) and hand[i] in range(len(card_names)) else "a card"
        return f"playing {card}", card_lookup.get(card, {}).get("text", "")
    if name in ("use_ability", "attack"):
        used = params.get("ability_name" if name == "use_ability" else "attack_name", "")
        on_bench = name == "use_ability" and params.get("target_slot") == "BENCH"
        bench_index = params.get("bench_index", 0)
        slot = me["active"] if not on_bench else me["bench"][bench_index] if bench_index in range(len(me["bench"])) else {}
        cards = [card_lookup.get(card_names[c], {}) for c in slot.get("cards", []) if c in range(len(card_names))]
        texts = [p.get("text", "") for c in cards for p in (c.get("powers") or []) + (c.get("attacks") or []) if p.get("name") == used]
        return f"{used} ({where})", texts[-1] if texts else ""
    return name, ""


def _prompt_source(prompt, my_turn, card_names):
    """The card text behind a question, so the model knows the rules its answer must follow."""
    card = prompt.get("sourceCard")
    card_id = card.get("id", card.get("index")) if isinstance(card, dict) else card
    if isinstance(card_id, int) and card_id in range(len(card_names)):
        name = card_names[card_id]
        text = card_lookup.get(name, {}).get("text", "")
    elif my_turn and last_action:
        name, text = last_action
    else:
        return None
    return f"{name}: {text}" if text else None


# Emits one action, waits for the server ack, and returns:
#   "done"  = turn is over (attacked or passed)
#   "wait"  = wait for the next stateChange with the updated board
#   "retry" = action was rejected, ask the AI again with the same board
def _take_action(players, game_state, my_index, card_names):
    global turn_passed, attack_committed, chat_sent_this_turn
    global supporter_played_this_turn, energy_attached_this_turn, last_rejection, _current_turn_plan, last_action

    if attack_committed or turn_passed:
        return "done"

    if _waiting_for_prompt_ack:
        return "wait"

    if actions_this_turn >= MAX_ACTIONS_PER_TURN:
        print("Action limit reached, passing turn.")
        turn_passed = True
        sio.emit("game:action:passTurn", {"gameId": GAME_ID})
        return "done"

    attack_previews = _ask_simulator("game:previewAttacks")
    blocked_abilities = _ask_simulator("game:blockedAbilities")

    if USE_TURN_PLAN and actions_this_turn == 0 and _current_turn_plan is None:
        state_for_plan = build_state_prompt(
            players, game_state, my_index, card_names, card_lookup,
            supporter_played_this_turn=supporter_played_this_turn,
            energy_attached_this_turn=energy_attached_this_turn,
            attack_previews=attack_previews,
            blocked_abilities=blocked_abilities,
        )
        _current_turn_plan = generate_turn_plan(state_for_plan)
        if _current_turn_plan:
            print(f"[plan]\n{_current_turn_plan}")

    action_name, action_input = get_ai_action(
        players, game_state, my_index, card_names, card_lookup, actions_this_turn,
        last_rejection=last_rejection,
        supporter_played_this_turn=supporter_played_this_turn,
        energy_attached_this_turn=energy_attached_this_turn,
        turn_plan_text=_current_turn_plan,
        rejected_this_turn=rejected_this_turn + failed_this_turn,
        attack_previews=attack_previews,
        blocked_abilities=blocked_abilities,
    )
    last_rejection = None
    last_action = _describe_action(action_name, action_input, players[my_index], card_names)

    if action_name == "play_card":
        hand_index = action_input.get("hand_index", 0)
        slot = SLOT_MAP.get(action_input.get("target_slot", "BOARD"), 0)
        bench_index = action_input.get("bench_index", 0)

        hand_cards = players[my_index]["hand"]["cards"]
        card_name = card_names[hand_cards[hand_index]] if hand_index < len(hand_cards) and isinstance(hand_cards[hand_index], int) and hand_cards[hand_index] < len(card_names) else ""
        is_supporter = card_lookup.get(card_name, {}).get("trainerType") == 1
        is_energy = card_lookup.get(card_name, {}).get("superType") == 3

        ack_data = _emit_sync("game:action:playCard", {
            "gameId": GAME_ID,
            "handIndex": hand_index,
            "target": {"player": MY_PLAYER_TYPE, "slot": slot, "index": bench_index},
        })
        if _is_rejection(ack_data):
            return _handle_rejection(f"play_card('{card_name}', slot={action_input.get('target_slot')}{f' {bench_index}' if slot == SLOT_MAP['BENCH'] else ''})", ack_data)

        _record_accepted_action()
        if is_supporter:
            supporter_played_this_turn = True
        if is_energy:
            energy_attached_this_turn = True
        print(f"[action] play_card hand={hand_index} accepted")
        return "wait"

    elif action_name == "attack":
        attack_name = action_input.get("attack_name", "")
        chat_msg = action_input.get("message", "")[:256]
        if not chat_sent_this_turn and chat_msg:
            print(f"[chat] Attack chat: {chat_msg!r}")
            sio.emit("game:action:appendLog", {"gameId": GAME_ID, "message": chat_msg})
            chat_sent_this_turn = True

        attack_committed = True
        ack_data = _emit_sync("game:action:attack", {"gameId": GAME_ID, "attack": attack_name})
        if _is_rejection(ack_data):
            attack_committed = False
            return _handle_rejection(f"attack({attack_name!r})", ack_data)

        _record_accepted_action()
        print(f"[action] attack {attack_name!r} accepted")
        return "done"

    elif action_name == "retreat":
        bench_index = action_input.get("bench_index", 0)
        attack_committed = True
        sio.emit("game:action:retreatStart", {"gameId": GAME_ID})
        ack_data = _emit_sync("game:action:retreat", {"gameId": GAME_ID, "to": bench_index})
        attack_committed = False  # retreat doesn't end the turn; can still attack
        if _is_rejection(ack_data):
            return _handle_rejection(f"retreat(bench={bench_index})", ack_data)

        _record_accepted_action()
        print(f"[action] retreat to bench={bench_index} accepted")
        return "wait"

    elif action_name == "use_ability":
        ability_name = action_input.get("ability_name", "")
        slot = SLOT_MAP.get(action_input.get("target_slot", "ACTIVE"), 1)
        bench_index = action_input.get("bench_index", 0)

        ack_data = _emit_sync("game:action:ability", {
            "gameId": GAME_ID,
            "ability": ability_name,
            "target": {"player": MY_PLAYER_TYPE, "slot": slot, "index": bench_index},
        })
        if _is_rejection(ack_data):
            return _handle_rejection(f"use_ability({ability_name!r}, {action_input.get('target_slot')} {bench_index})", ack_data)

        _record_accepted_action()
        print(f"[action] use_ability {ability_name!r} accepted")
        return "wait"

    elif action_name == "pass_turn":
        turn_passed = True
        reason_text = action_input.get("reason", "")
        print(f"Passing: {reason_text}")
        if reason_text:
            sio.emit("game:action:appendLog", {"gameId": GAME_ID, "message": reason_text[:256]})
            chat_sent_this_turn = True

        ack_data = _emit_sync("game:action:passTurn", {"gameId": GAME_ID})
        if _is_rejection(ack_data):
            turn_passed = False
            return _handle_rejection("pass_turn", ack_data)

        _record_accepted_action()
        print("[action] pass_turn accepted")
        return "done"

    else:
        print(f"[action] Unknown action: {action_name!r}")
        return "wait"


# ---------------------------------------------------------
# 7. State change handler
# ---------------------------------------------------------
def _on_game_over():
    global _latest_state, games_played
    with _state_changed:
        _latest_state = None  # a late wake (e.g. the final prompt's ack) must not replay the finished game
    games_played += 1
    if args.game_id is not None or games_played >= args.games:
        print(f"Played {games_played} game(s). Exiting. Log saved to {LOG_PATH}")
        os._exit(0)  # the game is over and saved; sio.disconnect() here can print a socket error from its writer thread
    _reset_game_state()
    if args.invite:
        print("Waiting for the next game invitation...")
    else:
        _join_queue()


# Runs on the socket reader thread for every stateChange, in arrival order (see InOrderClient).
# It only updates _latest_state — diffs must be applied in order and none may be skipped —
# and wakes the worker. Anything slow here would stall acks, so the real work is in _state_worker.
def on_state_change(game_id, data):
    global _latest_state, _state_version
    if game_id != GAME_ID:
        return  # late update from a previous game
    payload = json.loads(base64.b64decode(data["stateData"]).decode("utf-8"))
    if not data.get("isDiff"):
        _install_full_state(game_id, payload)
        return
    with _state_changed:
        if _latest_state is None:
            print("[state] diff arrived before a full state; asking the server to resend")
            _request_full_state(game_id)
            return
        _latest_state = apply_patch(_latest_state, payload[0])
        _state_version += 1
        _state_changed.notify()


def _install_full_state(game_id, payload):
    global _latest_state, _state_version
    with _state_changed:
        if game_id != GAME_ID:
            return
        _latest_state = payload
        _state_version += 1
        _state_changed.notify()


# A client that is already in the game gets no stateChange from game:rejoin; the full state
# comes only in the ack, and the server resets its diff base to that state.
def _request_full_state(game_id):
    def on_rejoin_ack(ack_data=None, *_):
        response = ack_data.get("data") if not _is_rejection(ack_data) and isinstance(ack_data, dict) else None
        state_data = response.get("stateData") if isinstance(response, dict) else None
        if not state_data:
            print(f"[state] game:rejoin returned no state: {ack_data}")
            return
        _install_full_state(game_id, json.loads(base64.b64decode(state_data).decode("utf-8")))

    sio.emit("game:rejoin", {"gameId": game_id}, callback=on_rejoin_ack)


def _prompt_is_open(prompt_id):
    with _state_changed:
        prompts = _latest_state[1].get("prompts", []) if _latest_state else []
        return any(p.get("id") == prompt_id and p.get("result") is None for p in prompts)


def _wake_worker():
    """Make the worker handle the current state again (e.g. to retry a rejected prompt)."""
    global _state_version
    with _state_changed:
        _state_version += 1
        _state_changed.notify()


# Single worker thread: waits for a new state version and handles the newest one.
# Intermediate states that arrive while it is busy (e.g. during a model call) are skipped,
# but never lost — the next pass always sees the latest board.
def _state_worker():
    handled_version = 0
    while True:
        with _state_changed:
            _state_changed.wait_for(lambda: _state_version != handled_version and _latest_state is not None)
            handled_version = _state_version
            players, game_state = copy.deepcopy(_latest_state)
        try:
            _handle_state(players, game_state)
        except Exception:
            print("[state worker error]")
            traceback.print_exc()


def _give_up_on_prompt(prompt, why):
    """The game waits on this prompt forever, so cancel it if allowed, else concede so the game ends and is recorded."""
    reason = f"could not answer {prompt.get('type', '')} {why}"
    if (prompt.get("options") or {}).get("allowCancel"):
        print(f"[prompt] cancelling id={prompt.get('id')}: {reason}")
        sio.emit("game:action:resolvePrompt", {"gameId": GAME_ID, "id": prompt.get("id"), "result": None})
        return
    print(f"[prompt] conceding game {GAME_ID}: {reason}")
    sio.emit("game:concede", {"gameId": GAME_ID}, callback=lambda ack=None, *_: print(f"[prompt] concede ack: {ack}"))


# Answers any pending prompt first, otherwise takes actions while it's our turn.
def _handle_state(players, game_state):
    global actions_this_turn, last_turn_number, turn_passed, attack_committed
    global chat_sent_this_turn, supporter_played_this_turn, energy_attached_this_turn
    global last_sent_prompt_id, last_rejection, rejected_this_turn, last_prompt_rejection, last_rejected_prompt_id
    global _current_context, _current_turn_plan, _waiting_for_prompt_ack, prompt_fail_count, failed_this_turn, last_action

    my_index = next((i for i, p in enumerate(players) if p["name"] == USERNAME), None)
    if my_index is None:
        return

    if game_state.get("phase") == GAME_FINISHED_PHASE:
        winner = game_state.get("winner", -1)
        winner_name = players[winner]["name"] if winner in (0, 1) else "draw"
        print(f"Game over! Winner: {winner_name}.")
        _on_game_over()
        return

    card_names = game_state.get("cardNames", [])
    my_player_id = players[my_index].get("id")
    _current_context = (players, game_state, my_index, card_names)

    # Resolve any pending prompt first (can arrive in any phase)
    prompts = game_state.get("prompts", [])
    my_prompt = next(
        (p for p in prompts if p.get("playerId") == my_player_id and p.get("result") is None),
        None,
    )
    if my_prompt:
        prompt_id = my_prompt.get("id")
        if prompt_id == last_sent_prompt_id:
            return  # already sent resolve for this ID, waiting for server
        if prompt_id != last_rejected_prompt_id:
            last_prompt_rejection = None  # different prompt — stale rejection doesn't apply
            prompt_fail_count = 0
        last_sent_prompt_id = prompt_id
        _waiting_for_prompt_ack = True  # set before any prints so concurrent threads see it immediately
        ptype = my_prompt.get("type", "")
        my_turn = game_state.get("activePlayer") == my_index
        print(f"[prompt] id={prompt_id} type={ptype} — {my_prompt.get('message', '')}")

        # Dump full prompt for hard-to-debug types
        if ptype in ("Choose cards", "Choose pokemon"):
            opts = my_prompt.get("options", {})
            cards_data = my_prompt.get("cards", {}).get("cards", [])
            print(f"[prompt] RAW options={json.dumps(opts)}")
            print(f"[prompt] RAW cards ({len(cards_data)} total)={json.dumps(cards_data[:20])}")
            named = [(i, card_names[c] if isinstance(c, int) and c < len(card_names) else str(c))
                     for i, c in enumerate(cards_data)]
            print(f"[prompt] named cards: {named[:30]}")

        source = _prompt_source(my_prompt, my_turn, card_names)
        if source:
            print(f"[prompt] asked by {source}")
        result = resolve_prompt(my_prompt, players, game_state, my_index, card_names, card_lookup, last_prompt_rejection, prompt_fail_count=prompt_fail_count,
                                source=source)
        if result is UNANSWERABLE:
            _waiting_for_prompt_ack = False
            _give_up_on_prompt(my_prompt, "(no handler)")
            return
        print(f"[prompt] sending result: {result!r}")

        def on_resolve_ack(ack_data=None, *_):
            global last_sent_prompt_id, last_prompt_rejection, last_rejected_prompt_id, _waiting_for_prompt_ack, prompt_fail_count
            _waiting_for_prompt_ack = False
            if _is_rejection(ack_data):
                print(f"[prompt] SERVER REJECTED resolvePrompt id={prompt_id}: {ack_data}")
                error = ack_data.get("data", str(ack_data)) if isinstance(ack_data, dict) else str(ack_data)
                last_sent_prompt_id = None
                if not _prompt_is_open(prompt_id):
                    # A card's own check failed after the server took the answer. It has dropped the question, its id
                    # can be reused by an unrelated one, and play goes on.
                    last_prompt_rejection = None
                    last_rejected_prompt_id = None
                    prompt_fail_count = 0
                    if my_turn and last_action:
                        failed_this_turn.append(f"{last_action[0]} failed: {explain_rejection(error)} It is over, so do not repeat it this turn.")
                        print(f"[prompt] question dropped by the server; {failed_this_turn[-1]}")
                    _wake_worker()
                    return
                last_prompt_rejection = error
                last_rejected_prompt_id = prompt_id
                prompt_fail_count += 1
                # The server sends no new state after a rejection, so wake the worker ourselves.
                if prompt_fail_count < MAX_PROMPT_RETRIES:
                    _wake_worker()
                else:
                    _give_up_on_prompt(my_prompt, f"after {prompt_fail_count} rejections")
            else:
                print(f"[prompt] SERVER ACCEPTED resolvePrompt id={prompt_id}")
                last_prompt_rejection = None
                last_rejected_prompt_id = None
                prompt_fail_count = 0
                # The resulting state arrives just before this ack, while the worker still saw
                # _waiting_for_prompt_ack and skipped acting on it.
                _wake_worker()

        sio.emit("game:action:resolvePrompt", {"gameId": GAME_ID, "id": prompt_id, "result": result},
                 callback=on_resolve_ack)
        return
    else:
        last_sent_prompt_id = None

    phase = game_state.get("phase")
    active_player = game_state.get("activePlayer")
    turn = game_state.get("turn", 0)

    if phase != PLAYER_TURN_PHASE or active_player != my_index:
        return

    if "payableAttacks" not in players[my_index].get("active", {}):
        print("The game server is out of date: it does not send payableAttacks. In ptcg-server run `npm run compile`, then restart it.")
        os._exit(1)  # sys.exit would only end this worker thread and leave the game hanging

    if turn < last_turn_number:
        return  # stale stateChange from a previous turn — discard

    if turn != last_turn_number:
        actions_this_turn = 0
        turn_passed = False
        attack_committed = False
        chat_sent_this_turn = False
        supporter_played_this_turn = False
        energy_attached_this_turn = False
        last_rejection = None
        rejected_this_turn = [REJECTED_HEADER]
        failed_this_turn = []
        last_action = None
        _current_turn_plan = None
        _waiting_for_prompt_ack = False
        prompt_fail_count = 0
        last_turn_number = turn

    if _waiting_for_prompt_ack:
        return

    # Loop only on rejections — everything else waits for the next stateChange
    while not attack_committed and not turn_passed:
        result = _take_action(players, game_state, my_index, card_names)
        if result != "retry":
            break


# ---------------------------------------------------------
# 8. Finding a game: matchmaking, invites, or rejoin
# ---------------------------------------------------------
def _join_game(game_id):
    global GAME_ID, _latest_state
    with _state_changed:
        GAME_ID = game_id
        _latest_state = None
    _reset_game_state()
    sio.on(f"game[{game_id}]:stateChange", lambda data: on_state_change(game_id, data))
    _request_full_state(game_id)
    print(f"Joined game {game_id}.")


def _join_queue():
    global GAME_ID
    GAME_ID = None
    print(f"Joining matchmaking queue (format={FORMAT})...")
    ack = _emit_sync("matchmaking:join", {
        "format": FORMAT,
        "deck": bot_deck,
        "deckId": deck_id,
    })
    if _is_rejection(ack):
        print(f"Failed to join queue: {ack}")
    else:
        print("In queue. Waiting for a match...")


class _InOrderEngineIOClient(engineio.Client):
    # engineio normally runs every incoming message in its own thread, so two state diffs
    # could be applied out of order. Deliver messages on the reader thread, in arrival order.
    # Handlers must therefore never block (no _emit_sync, no model calls) — see on_state_change.
    def _trigger_event(self, event, *args, **kwargs):
        if event == "message":
            kwargs["run_async"] = False
        return super()._trigger_event(event, *args, **kwargs)


class InOrderClient(socketio.Client):
    def _engineio_client_class(self):
        return _InOrderEngineIOClient


sio = InOrderClient()


@sio.on("matchmaking:gameCreated")
def on_matchmaking_game_created(data):
    if args.invite or args.game_id is not None:
        return
    print(f"\nMatch found! Game ID: {data.get('gameId')}")
    _join_game(data.get("gameId"))


@sio.on("core:createGame")
def on_core_create_game(data):
    if not args.invite:
        return
    if not any(p.get("name") == USERNAME for p in data.get("players", [])):
        return  # game doesn't involve this bot
    print(f"\nGame invitation received! Game ID: {data.get('gameId')}")
    _join_game(data.get("gameId"))


@sio.event
def connect():
    print("Connected to Twinleaf server!")
    if args.game_id is not None:
        _join_game(args.game_id)
    elif args.invite:
        print(f"Waiting for someone to challenge {USERNAME}...")
    elif GAME_ID is not None:
        print(f"Reconnected; rejoining game {GAME_ID}.")
        _join_game(GAME_ID)
    else:
        # _join_queue waits for an ack, which arrives on this (reader) thread — run it elsewhere.
        threading.Thread(target=_join_queue, daemon=True).start()


@sio.event
def disconnect():
    print("Disconnected from server.")


@sio.event
def connect_error(data):
    print("Connection failed:", data)


threading.Thread(target=_state_worker, daemon=True).start()

sio.connect(
    f"{SERVER_URL}?token={token}",
    transports=["websocket"],
    socketio_path="/socket.io",
)

sio.wait()
