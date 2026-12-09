"""The only operations available to the model, in either sandbox backend."""

from pathlib import Path
from tempfile import NamedTemporaryFile

READ = "read_greeting"
REPLACE = "replace_greeting"
ORIGINAL = "Hello, world!"
UPDATED = "Hello, Cadence!"


def valid_tool(name: str, args: dict) -> bool:
    if name == READ:
        return args == {}
    return (
        name == REPLACE
        and isinstance(args, dict)
        and args.keys() == {"expected", "replacement"}
        and all(
            isinstance(value, str)
            and 0 < len(value) <= 120
            and value.isprintable()
            for value in args.values()
        )
    )


def run_tool(path: Path, name: str, args: dict) -> dict:
    if not valid_tool(name, args):
        return {"content": "Invalid fixture tool or arguments.", "is_error": True}

    try:
        current = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        current = ORIGINAL

    if name == READ or current == args["replacement"]:
        # A retry after a committed write and a lost reply returns the same result.
        return {"content": current, "is_error": False}
    if current != args["expected"]:
        return {"content": "Greeting did not match the expected value.", "is_error": True}

    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as staged:
        staged.write(args["replacement"].encode("utf-8"))
        staged.close()
        Path(staged.name).replace(path)
    return {"content": args["replacement"], "is_error": False}
