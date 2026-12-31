"""Players that choose one of the options the engine offers. The engine offers only legal ones."""
import random

import anthropic

import board
from pathlib import Path

RULES = (Path(__file__).parent / "prompts" / "player.md").read_text(encoding="utf-8")
MAX_BAD_ANSWERS = 3

PLAN_TOOL = {
    "name": "plan_turn",
    "description": "Write down the plan for this whole turn before the first action.",
    "input_schema": {
        "type": "object",
        "properties": {
            "situation": {"type": "string", "description": "1-2 sentences: who is ahead, threats and chances."},
            "steps": {"type": "array", "items": {"type": "string"}, "description": "The actions of this turn in order."},
        },
        "required": ["situation", "steps"],
    },
}
CHOOSE_TOOL = {
    "name": "choose_option",
    "description": "Answer the current decision with the number of one of its options.",
    "input_schema": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "One short sentence: why this option is best."},
            "option": {"type": "integer", "description": "The number in front of the option."},
        },
        "required": ["reason", "option"],
    },
}


class ModelStopped(Exception):
    """The model service can't be used, so the game can't go on fairly."""


class RandomPlayer:
    """Chooses at random. Free, for testing everything except the model."""

    def __init__(self, seed):
        self.stats = {}
        self._random = random.Random(seed)

    def choose(self, view):
        options = view["decision"]["options"]
        busy = [o for o in options if o["kind"] not in ("attack", "end", "retreat")]
        return self._random.choice(busy or options)["i"], ""


class ModelPlayer:
    """Asks a Claude model. One turn plan, then one call for each decision that has a real choice."""

    def __init__(self, client, model, deck, cards, plan=True, say=print):
        self._client, self._model, self._deck, self._cards = client, model, deck, cards
        self._plans, self._say = plan, say
        self._plan = (None, "")
        self.stats = {"calls": 0, "bad_answers": 0, "fallbacks": 0, "input_tokens": 0, "output_tokens": 0,
                      "cache_read_tokens": 0, "cache_write_tokens": 0}
        # The same for the whole game, so it is cached and later calls pay a tenth for it.
        text = f"{RULES}\n\n# Your deck\n\nYour 60 cards, with their text:\n\n{board.deck_text(deck, cards)}"
        self._system = [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]

    def choose(self, view):
        options = view["decision"]["options"]
        if len(options) == 1:
            return options[0]["i"], "only option"
        position = board.describe(view, self._deck, self._cards)
        ask = board.question(view)
        if self._plans and view["decision"]["why"] == "Main" and self._plan[0] != view["turn"]:
            self._plan = (view["turn"], self._make_plan(position, ask))
        plan = f"\n\nYOUR PLAN FOR THIS TURN (change it if the board changed):\n{self._plan[1]}" if self._plan[0] == view["turn"] and self._plan[1] else ""

        prompt = f"{position}{plan}\n\n{ask}\n\nAnswer with choose_option."
        problem = ""
        for _ in range(MAX_BAD_ANSWERS):
            answer = self._call(prompt + problem, CHOOSE_TOOL) or {}
            option = answer.get("option")
            if type(option) is int and 0 <= option < len(options):
                return option, str(answer.get("reason", ""))
            self.stats["bad_answers"] += 1
            problem = f"\n\nYour last answer was {option!r}. That is not an option. Give a number from 0 to {len(options) - 1}."
        self.stats["fallbacks"] += 1
        return self._safe(options), "FALLBACK: the model gave no valid option"

    def _make_plan(self, position, ask):
        plan = self._call(
            f"{position}\n\n{ask}\n\nBefore the first action, plan your whole turn with plan_turn. Say whether you can "
            "Knock Out a Pokémon this turn, and which Energy, evolutions, cards and Abilities get you there.", PLAN_TOOL) or {}
        steps = plan.get("steps")
        if not isinstance(steps, list):
            return ""
        text = "\n".join([str(plan.get("situation", ""))] + [f"  {k}. {s}" for k, s in enumerate(steps, 1)])
        self._say(f"PLAN: {text}")
        return text

    @staticmethod
    def _safe(options):
        """Stops instead of doing something at random."""
        return next((o["i"] for o in options if o["kind"] in ("end", "done", "no")), options[0]["i"])

    def _call(self, prompt, tool):
        # Claude 5 models reject a forced tool and always think first, which needs more room.
        forced = "-4-" in self._model
        try:
            answer = self._client.messages.create(
                model=self._model,
                max_tokens=1024 if forced else 16000,
                system=self._system,
                tools=[PLAN_TOOL, CHOOSE_TOOL],
                tool_choice={"type": "tool", "name": tool["name"]} if forced else {"type": "auto"},
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.APIError as e:
            raise ModelStopped(f"{type(e).__name__}: {e}") from e
        except RuntimeError as e:  # the SDK's error for missing AWS credentials
            raise ModelStopped(str(e)) from e
        self.stats["calls"] += 1
        u = answer.usage
        self.stats["input_tokens"] += u.input_tokens
        self.stats["output_tokens"] += u.output_tokens
        self.stats["cache_read_tokens"] += u.cache_read_input_tokens or 0
        self.stats["cache_write_tokens"] += u.cache_creation_input_tokens or 0
        for block in answer.content:
            if block.type == "tool_use" and block.name == tool["name"] and isinstance(block.input, dict):
                return block.input
        return None
