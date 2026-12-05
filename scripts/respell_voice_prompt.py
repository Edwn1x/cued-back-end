"""Generate prompts/voice_v2.md from prompts/voice.md: the same rules and tool discipline, with
every quoted example re-spelled out of the retired slang register (plain_voice.plainify, keeping
the few everyday abbreviations the standard voice allows).

    python scripts/respell_voice_prompt.py            # writes prompts/voice_v2.md
    python scripts/respell_voice_prompt.py --check    # exits 1 when voice_v2.md is out of date

Only text inside double quotes on one line is touched ("u eat yet" → "You eat yet"), plus the
bold lines of quoted example exchanges ("> **…**"). Rules, tool names, code spans and headings
are copied as they are. voice.md stays the source: edit it, then run this.
"""
from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
SRC = os.path.join(ROOT, "prompts", "voice.md")
DST = os.path.join(ROOT, "prompts", "voice_v2.md")

HEADER = ("<!-- GENERATED from voice.md by scripts/respell_voice_prompt.py: quoted examples re-spelled into "
          "standard English. Edit voice.md, then re-run the script. -->\n")


def build() -> str:
    with open(SRC, encoding="utf-8") as f:
        src = f.read()
    from plain_voice import respell_prompt
    return HEADER + respell_prompt(src)


def main() -> int:
    out = build()
    if "--check" in sys.argv:
        try:
            with open(DST, encoding="utf-8") as f:
                return 0 if f.read() == out else 1
        except FileNotFoundError:
            return 1
    with open(DST, "w", encoding="utf-8") as f:
        f.write(out)
    print(f"wrote {DST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
