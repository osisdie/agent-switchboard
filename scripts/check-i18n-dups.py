#!/usr/bin/env python3
"""Check that the page's zh-TW dictionary lists no key twice.

Usage: scripts/check-i18n-dups.py [PAGE]      (default: artifact/board.html)

artifact/board.html keeps its zh-TW strings in one object literal (function ZH_TW), keyed by the
English UI string. A key listed twice is legal JS: the later entry silently wins, so two
translations of one string can disagree unnoticed. Static: no browser, no playwright, so CI runs
it (tests/run.sh) and tests/test_page_i18n.py runs it before its browser checks.

Exit 0 = no duplicates, 1 = duplicates (each key and its values on stderr), 2 = the dictionary
could not be found or read.
"""
import json
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def duplicate_keys(page):
    """[(key, [values])] for every key the zh-TW dictionary of PAGE lists more than once."""
    with open(page, encoding="utf-8") as fh:
        src = fh.read()
    body = src[src.index("function ZH_TW() {"):]
    body = body[body.index("return {") + len("return "):body.index("\n    };") + 6]
    seen = {}

    def pairs(ps):
        for k, v in ps:
            seen.setdefault(k, []).append(v)
        return dict(ps)
    json.loads(re.sub(r",\s*}$", "}", body.strip()), object_pairs_hook=pairs)
    return [(k, vs) for k, vs in seen.items() if len(vs) > 1]


def main(argv):
    page = argv[1] if len(argv) > 1 else os.path.join(REPO, "artifact", "board.html")
    try:
        dups = duplicate_keys(page)
    except (OSError, ValueError) as exc:
        sys.stderr.write("check-i18n-dups: cannot read the zh-TW dictionary of %s: %s\n" % (page, exc))
        return 2
    for k, vs in dups:
        sys.stderr.write("check-i18n-dups: %s is listed %d times: %s\n"
                         % (json.dumps(k, ensure_ascii=False), len(vs),
                            " / ".join(json.dumps(v, ensure_ascii=False) for v in vs)))
    return 1 if dups else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
