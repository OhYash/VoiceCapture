"""Application entry point for `python3 -m voicecapture`."""

from __future__ import annotations

import sys

from .app import VoiceCaptureApplication


def main(argv: list[str] | None = None) -> int:
    app = VoiceCaptureApplication()
    return app.run(sys.argv if argv is None else argv)


if __name__ == "__main__":
    raise SystemExit(main())
