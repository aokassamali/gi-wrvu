"""Closed technical details shared by local diagnostics, usage and feedback."""

import builtins
import sqlite3
import traceback
from pathlib import Path

# Check actual classes, not user-defined names or claimed module strings.
CLASSES = {
    cls: cls.__name__
    for module in (builtins, sqlite3)
    for cls in vars(module).values()
    if isinstance(cls, type) and issubclass(cls, BaseException)
}
NAMES = frozenset(CLASSES.values()) | {"Error"}
PACKAGE = Path(__file__).parent
MODULES = frozenset(
    ".".join(path.relative_to(PACKAGE.parent).with_suffix("").parts)
    for path in PACKAGE.rglob("*.py")
)
SCRIPTS = {"tracker.js", "hospital.js", "htmx-2.0.8.min.js", "errors.js"}


def details(exc):
    trace = []
    for frame, line in traceback.walk_tb(exc.__traceback__):
        module = frame.f_globals.get("__name__")
        if module == "__main__":
            module = getattr(frame.f_globals.get("__spec__"), "name", None)
        if module in MODULES and 0 < line <= 9999:
            trace.append(f"{module}:{line}")
    return {"error": CLASSES.get(type(exc), "Error"), "trace": trace[-8:]}


def validate(data):
    if type(data) is not dict:
        raise ValueError
    if data.keys() == {"script", "line"}:
        if (
            type(data["script"]) is not str
            or data["script"] not in SCRIPTS
            or type(data["line"]) is not int
            or not 1 <= data["line"] <= 9999
        ):
            raise ValueError
        return
    if (
        data.keys() != {"error", "trace"}
        or type(data["error"]) is not str
        or data["error"] not in NAMES
        or type(data["trace"]) is not list
        or len(data["trace"]) > 8
    ):
        raise ValueError
    for pair in data["trace"]:
        if type(pair) is not str:
            raise ValueError
        module, _, line = pair.partition(":")
        if module not in MODULES or not (
            1 <= len(line) <= 4
            and line.isascii()
            and line.isdecimal()
            and not line.startswith("0")
        ):
            raise ValueError


def place(data):
    if "script" in data:
        return f"{data['script']}:{data['line']}"
    return " · ".join([data["error"], *data["trace"][-1:]])


def describe(data):
    if "script" in data:
        return place(data)
    return " · ".join([data["error"], *data["trace"]])
