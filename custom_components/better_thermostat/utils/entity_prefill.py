"""The entity a new entry suggests, chosen from the entries that exist."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime


def suggested_entity(
    stored: Iterable[tuple[object, datetime]], exists: Callable[[str], bool]
) -> str | None:
    """Return the entity id most entries store, or ``None`` without a candidate.

    ``stored`` pairs each entry's value with the entry's creation time. A value
    that is not a non-empty string, and an entity id ``exists`` rejects, is not
    a candidate. The value used by the most entries wins; on a tie the value of
    the most recently created entry wins.
    """
    uses: Counter[str] = Counter()
    newest: dict[str, datetime] = {}
    for value, created_at in stored:
        if not isinstance(value, str) or not value or not exists(value):
            continue
        uses[value] += 1
        newest[value] = max(newest.get(value, created_at), created_at)
    if not uses:
        return None
    return max(uses, key=lambda value: (uses[value], newest[value]))
