"""Fixed read-only entry; older images fail with a missing module, not mutation."""

from .kafka_topics import main as topics_main


def main() -> None:
    topics_main(verify_only=True)


if __name__ == "__main__":
    main()
