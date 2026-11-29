"""Module execution entrypoint (`python -m doublewifi`)."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
