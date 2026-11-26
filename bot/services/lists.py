"""What a list on screen holds — its buttons carry an index into it and the list's token —, by chat and kind: kept
out of the chat's FSM, so a form started meanwhile (which clears that) leaves the list on screen working. Only the
chat's latest list of a kind is live: its token on the buttons tells an older one's (bot/routers/accounts/)."""

_kept: dict[tuple[int, str], dict] = {}


def keep(chat_id: int, kind: str, **data):
    _kept[(chat_id, kind)] = data


def get(chat_id: int, kind: str) -> dict:
    """The chat's latest list of `kind`; {} if there is none (none shown since the bot's start)."""
    return _kept.get((chat_id, kind), {})
