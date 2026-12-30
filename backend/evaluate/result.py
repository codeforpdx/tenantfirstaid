"""A return type for functions that can fail.

A function that returns a Result shows in its signature that it can fail, and
the type checker rejects a caller that uses the value without handling the
failure. For a value that may be absent without anything being wrong, use
Optional instead.
"""

from dataclasses import dataclass
from typing import Union


@dataclass(frozen=True)
class Ok[T]:
    """A success, with its value."""

    value: T


@dataclass(frozen=True)
class Err:
    """A failure, with the exception that explains it."""

    error: Exception


type Result[T] = Union[Ok[T], Err]


def unwrap[T](result: Result[T]) -> T:
    """Return the value, or raise the error.

    Call this only where a failure has to become an exception, such as in an
    evaluator, because LangSmith records a failed judge only when it raises.
    """
    if isinstance(result, Err):
        raise result.error
    return result.value
