"""Strict JSON object decoding for benchmark files.

``json.loads`` silently keeps the last of two members with the same name, so a file
can carry one value for this reader and another for a first-wins reader. Passing
:func:`unique_object` as ``object_pairs_hook`` rejects such files at every level.
Names are compared after JSON unescaping, so ``"a"`` and ``"\\u0061"`` collide.
"""

from __future__ import annotations

__all__ = ["MAX_NAME_CHARS", "DuplicateKeyError", "unique_object"]

MAX_NAME_CHARS = 32


class DuplicateKeyError(ValueError):
    """A JSON object repeats a member name. The message holds a short escaped name."""

    def __init__(self, key: str) -> None:
        shown = ascii(key[:MAX_NAME_CHARS])
        if len(key) > MAX_NAME_CHARS:
            shown += " (truncated)"
        super().__init__(f"duplicate JSON member name {shown}")
        self.name = shown


def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build an object from decoded members, refusing any repeated name."""

    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(key)
        result[key] = value
    return result
