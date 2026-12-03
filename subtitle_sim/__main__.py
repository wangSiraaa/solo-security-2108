"""Entry point: ``python3 -m subtitle_sim ...``.

Dispatches the supplementary listening desk (``supplement``) in addition to the
existing simulcast CLI (which owns ``init/send/view/turntable/...``).
"""
from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    argv = sys.argv[1:]
    if argv and argv[0] in ("supplement", "补听席"):
        from .supplement_cli import supplement_main

        raise SystemExit(supplement_main(argv[1:]))
    raise SystemExit(main(argv))
