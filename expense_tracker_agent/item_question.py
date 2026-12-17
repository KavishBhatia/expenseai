"""Ask 'what was this for?' in the web chat when a message has only an amount and a store.

Some stores sell many kinds of things (Edeka: groceries, personal care, alcohol, ...). A prompt cannot
make the model ask every time, so the web chat decides here, in code, before the model sees the
message. The Apple Pay Shortcut does not use this: a payment sends only the store and must be saved
without a question.

One question can be open at a time (the app has one user and one chat). The answer is joined to the
waiting message ("1.29 at Netto" + "beer" -> "1.29 at Netto for beer") and sent on as usual.
"""
import re
import threading
import time
from typing import Callable, Optional

from expense_tracker_agent.offline_rules import parse_expense_text

ASK = "ask"
SEND = "send"
QUESTION = "What was this for? (groceries, personal care, alcohol, other)"
WAIT_SECONDS = 600          # an unanswered question is forgotten after ten minutes
MAX_ANSWER_WORDS = 5

STORES = frozenset({
    "edeka", "rewe", "lidl", "aldi", "netto", "kaufland", "dm", "rossmann", "müller", "muller",
    "action", "tedi", "woolworth", "amazon",
})

_DATE_PREFIX = re.compile(r"^On \d{4}-\d{2}-\d{2}: ")
_lock = threading.Lock()
_waiting: Optional[tuple[str, float]] = None      # (the message that is waiting, when it was asked)


def reset() -> None:
    global _waiting
    with _lock:
        _waiting = None


def _store_without_item(text: str) -> bool:
    """True for 'amount + one of STORES' and nothing that says what was bought."""
    parsed = parse_expense_text(_DATE_PREFIX.sub("", text))
    if parsed is None or not parsed.merchant:
        return False
    store = parsed.merchant.strip().lower()
    return store in STORES and parsed.description.strip().lower() == store


def _looks_like_an_answer(text: str) -> bool:
    body = _DATE_PREFIX.sub("", text).strip()
    return (bool(body) and len(body.split()) <= MAX_ANSWER_WORDS
            and not re.search(r"\d", body) and "?" not in body)


def decide(text: str, now: Callable[[], float] = time.monotonic) -> tuple[str, str]:
    """Return (ASK, the question) or (SEND, the text to give to the agent)."""
    global _waiting
    with _lock:
        waiting, _waiting = _waiting, None
        if waiting is not None and now() - waiting[1] <= WAIT_SECONDS and _looks_like_an_answer(text):
            return SEND, f"{waiting[0]} for {_DATE_PREFIX.sub('', text).strip()}"
        if _store_without_item(text):
            _waiting = (text, now())
            return ASK, QUESTION
        return SEND, text
