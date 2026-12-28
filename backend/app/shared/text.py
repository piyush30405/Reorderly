"""Reusable text types for request schemas."""

from typing import Annotated

from pydantic import AfterValidator


def _is_surrogate(char: str) -> bool:
    return "\ud800" <= char <= "\udfff"


def _require_storable_text(value: str) -> str:
    # PostgreSQL text cannot store NUL, and a lone surrogate (a JSON escape such as "\ud800"
    # without its partner) cannot be encoded as UTF-8. Either would otherwise fail at the
    # database instead of being reported as a validation error. A correctly paired escape
    # ("\ud83e\udd5b") is decoded by the JSON parser into one character and passes.
    if "\x00" in value:
        raise ValueError("Text must not contain NUL characters")
    if any(_is_surrogate(char) for char in value):
        raise ValueError("Text must not contain unpaired surrogate characters")
    return value


SafeText = Annotated[str, AfterValidator(_require_storable_text)]
"""Text that PostgreSQL can store: no NUL characters and no unpaired surrogates."""
