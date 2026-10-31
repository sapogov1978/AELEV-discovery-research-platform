"""Entrypoints for Discovery Scope owner-local roles."""

import sys

from .api import serve
from .publisher import run
from .topics import run as run_topics


def main() -> None:
    if sys.argv[1:] == ["api"]:
        serve()
        return
    if sys.argv[1:] == ["outbox"]:
        run()
        return
    if sys.argv[1:] == ["topics"]:
        run_topics()
        return
    raise SystemExit("DSC_RUNTIME_ROLE_INVALID")


if __name__ == "__main__":
    main()
