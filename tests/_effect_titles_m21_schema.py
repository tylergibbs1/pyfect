"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
Schema, encodings (YAML, TOML, XML and others) and crypto.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/encoding/Yaml.test.ts": (
        "reads %s with parse and parseAll",
        "converts %s flow keys like block keys",
        "keeps NBSP and U+2028 %s",
    ),
}
