"""Text the database can hold."""

from __future__ import annotations


def db_safe(value: str) -> str:
    """No NUL (Postgres refuses it in text) and no lone surrogate (half an emoji: not UTF-8, shown as "?")."""
    return value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def db_text(value: str | None, limit: int | None = None) -> str | None:
    """db_safe, never longer than `limit`, trimmed; empty -> None."""
    if not value:
        return None
    value = db_safe(value)
    if limit is not None:
        value = value[:limit]
    return value.strip() or None


def has_bad_chars(value: str) -> bool:
    """A NUL or a lone surrogate: never stored, so never found either."""
    return "\x00" in value or any("\ud800" <= c <= "\udfff" for c in value)
