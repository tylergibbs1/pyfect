"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
Schema, encodings (YAML, TOML, XML and others) and crypto.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/encoding/Yaml.test.ts": (
        "rejects block keys with content after their closing quote",
        "keeps a quoted hash and continues a plain scalar after a document start marker",
        "rejects a plain scalar continuing after a comment on a document start line",
        "rejects %s with parse and parseAll",
        "keeps flow indicators and colons in quoted keys and values",
        "rejects an empty key without a value",
        "parses a dash followed by content or a key's colon",
        "resolves plain scalars with the core schema",
        "parses YAML 1.2.2 example 8.15 (block sequence entry types)",
        "rejects a tab before a %s",
        "rejects a sequence on the %s",
        "parses %s as an empty stream",
        "scopes anchors to their document",
        "rejects a document whose merges copy more than 100,000 keys",
        "merges within the budget",
        "rejects content that does not match %s in %j",
        "keeps ampersands inside plain scalars",
        "keeps exclamation marks inside plain scalars",
        "reads quoted keys that start with a property indicator as text",
        "reads ? before an adjacent colon as a plain key in %j",
        "allows 1000 nested %s collections",
        "counts a sequence item's mapping before its first value",
        "rejects deeper %s nesting",
    ),
}
