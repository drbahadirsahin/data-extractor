"""Errors that services raise for the user to read."""

from __future__ import annotations


class ServiceError(Exception):
    """A problem the user can act on; the message is written for them and shown as is."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code
