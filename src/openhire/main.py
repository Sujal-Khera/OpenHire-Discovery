"""Module entry point for ``python -m openhire``."""

from __future__ import annotations

import sys
from typing import Sequence

from .cli import run


def _configure_utf8_streams() -> None:
    """Ensure Windows consoles emit UTF-8 JSON without UnicodeEncodeError."""

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001 - non-standard stream wrappers
                pass


def main(argv: Sequence[str] | None = None) -> int:
    _configure_utf8_streams()
    try:
        code, output = run(argv)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except SystemExit as exc:
        if isinstance(exc.code, int):
            return exc.code
        return 1 if exc.code else 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary reports and exits
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if output is not None:
        print(output)
    return code


if __name__ == "__main__":  # pragma: no cover - exercised via __main__.py
    raise SystemExit(main())
