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

_QUOTED = re.compile(r'(["“])([^"“”\n]{2,400})(["”])')
_CODE = re.compile(r"`[^`\n]*`")
_EXAMPLE_LINE = re.compile(r"^(>\s*\*\*)(.+?)(\*\*\s*)$")
HEADER = ("<!-- GENERATED from voice.md by scripts/respell_voice_prompt.py: quoted examples re-spelled into "
          "standard English. Edit voice.md, then re-run the script. -->\n")


def _respell(text: str) -> str:
    from plain_voice import plainify, KEPT_ABBREVIATIONS
    return plainify(text, keep=KEPT_ABBREVIATIONS)


def _line(line: str) -> str:
    held: list[str] = []

    def _hold(m):
        held.append(m.group(0))
        return f"\x01{len(held) - 1}\x01"
    m = _EXAMPLE_LINE.match(line)
    if m:
        return m.group(1) + " --- ".join(_respell(part) for part in m.group(2).split(" --- ")) + m.group(3)
    t = _CODE.sub(_hold, line)
    t = _QUOTED.sub(lambda q: q.group(1) + _respell(q.group(2)) + q.group(3), t)
    for i, code in enumerate(held):
        t = t.replace(f"\x01{i}\x01", code)
    return t


def build() -> str:
    with open(SRC, encoding="utf-8") as f:
        src = f.read()
    return HEADER + "\n".join(_line(ln) for ln in src.split("\n"))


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
