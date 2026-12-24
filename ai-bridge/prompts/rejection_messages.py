REJECTION_MESSAGES = {
    "POWER_ALREADY_USED": (
        "That Pokémon already used this Ability this turn. It cannot be used again until your next turn."
    ),
    "CANNOT_USE_POWER": (
        "That Ability cannot be used right now. Read its text for what it needs."
    ),
    "CAN_ONLY_SELECT_TWO_DIFFERENT_ENERGY_TYPES": (
        "You picked two energy cards of the SAME type. "
        "You must pick energy cards of DIFFERENT types (e.g. one Fire Energy and one Psychic Energy)."
    ),
    "PROMPT_INVALID_RESULT": (
        "Your selection was invalid. Check the eligible indices and constraints carefully."
    ),
    "CANNOT_ATTACK_ON_FIRST_TURN": (
        "You cannot attack on the very first turn of the game. Pass your turn instead."
    ),
    "ENERGY_ALREADY_ATTACHED": (
        "You already attached an Energy card this turn. You may only attach 1 Energy per turn. Do not play another Energy card."
    ),
    "CANNOT_PLAY_THIS_CARD": (
        "That card cannot be played in that slot or at this time. Check the card type and target slot. Choose a different card to play."
    ),
    "UNKNOWN_CARD": (
        "The hand_index you chose is out of range. Use an index between 0 and the last card shown in your hand."
    ),
    "NOT_ENOUGH_ENERGY": (
        "You do not have enough Energy cards attached to that Pokémon to use the action you just tried. This could be an attack or a retreat or ability. Check the Energy requirements for the action and the Energy cards attached to that Pokémon."
    
    ),
    "UNKNOWN_ATTACK": (
        "That attack name does not exist on your active Pokémon. Use the exact attack name shown in the board state."
    ),
    "CANNOT_RETREAT": (
        "You cannot retreat right now. Your Pokémon may not have enough energy to pay the retreat cost, "
        "or a card effect is preventing retreat."
    ),
    "RETREAT_ALREADY_USED": (
        "You already retreated this turn. You can only retreat once per turn."
    ),
    "POKEMON_CANT_EVOLVE_THIS_TURN": (
        "That Pokémon cannot evolve this turn. You cannot evolve a Pokémon that was played this turn, "
        "already evolved this turn, or on your very first turn."
    ),
    "POKEMON_TOOL_ALREADY_ATTACHED": (
        "That Pokémon already has a Tool card attached. Only one Tool can be attached per Pokémon."
    ),
    "BLOCKED_BY_ABILITY": (
        "That action is blocked by an Ability in play. Check both players' Pokémon for Abilities that restrict this action."
    ),
    "BLOCKED_BY_EFFECT": (
        "That action is blocked by a card effect currently in play."
    ),
    "BLOCKED_BY_SPECIAL_CONDITION": (
        "That action is blocked by a Special Condition (Asleep or Paralyzed prevents attacking and retreating)."
    ),
    "SAME_STADIUM_ALREADY_IN_PLAY": (
        "That Stadium is already in play. You cannot play a duplicate of the current Stadium."
    ),
    "SUPPORTER_ALREADY_PLAYED": (
        "You already played a Supporter this turn. You may only play one Supporter per turn. You cannot play another supporter card."
        " On Turn 1 of the game, the player going first cannot play a Supporter at all."
    ),
    "INVALID_PROMPT_RESULT": (
        "Your response did not match the expected format. Check the prompt instructions and input schema carefully."
    )
}


def explain_rejection(error) -> str:
    """Plain-language reason for a server error code, or the code itself if we have none."""
    return next((text for code, text in REJECTION_MESSAGES.items() if code in str(error)), str(error))
