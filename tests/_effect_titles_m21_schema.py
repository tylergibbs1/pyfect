"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
Schema, encodings (YAML, TOML, XML and others) and crypto.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/encoding/Yaml.test.ts": (
        "keeps a quoted hash and continues a plain scalar after a document start marker",
        "rejects a plain scalar continuing after a comment on a document start line",
        "keeps flow indicators and colons in quoted keys and values",
        "parses YAML 1.2.2 example 8.15 (block sequence entry types)",
        "parses %s as an empty stream",
        "scopes anchors to their document",
        "reads quoted keys that start with a property indicator as text",
        "reads ? before an adjacent colon as a plain key in %j",
    ),
}
