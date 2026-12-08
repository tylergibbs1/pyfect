"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
Schema, encodings (YAML, TOML, XML and others) and crypto.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/JsonSchema.test.ts": ("reports references in schema positions via onReference",),
    "effect/test/crypto/KeyFormat.test.ts": (
        "decodes and encodes ML-DSA, reducing a PKCS#8 key holding the expanded key to its seed",
    ),
    "effect/test/crypto/Signature.test.ts": ("signs ML-DSA with keys from a SecureRandom seed",),
    "effect/test/encoding/Ini.test.ts": (
        "replaces scalar and array values with matching sections and merges repeated sections",
    ),
    "effect/test/encoding/SchemaBinary.test.ts": (
        "validates encoding through the codec's type projection",
        "owns decoded bytes when a whole frame arrives in a Node Buffer",
    ),
    "effect/test/encoding/Tar.test.ts": (
        "omits the end-of-archive marker when omitEndOfArchive is true",
    ),
    "effect/test/encoding/Toml.test.ts": (
        "parses TOML 1.1 inline tables, escapes, and times without seconds",
    ),
    "effect/test/encoding/Xml.test.ts": ("resolves names against the namespaces in scope",),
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
        "prints scalars, nested collections, and empty collections",
        "round-trips nested sequences and root scalars through the reference parser",
        "prints %j as %s so it re-parses as the same string",
        "quotes strings and keys that start with a document marker",
        "quotes mapping keys that would re-parse as other types",
        "quotes strings and keys that YAML 1.1 parsers read as other types",
        "reads toJSON once and calls it with its receiver and key",
        "quotes the merge key so it stays a literal key",
        "fails for keys that do not fit an implicit key once printed",
        "prints a multiline string %s as a literal block scalar when it is representable",
        "escapes %s so the output contains only printable characters",
        "escapes an interior byte order mark in a mapping key",
        "prints non-finite numbers and negative zero so they round-trip",
        "omits undefined properties, prints undefined items as null, and applies toJSON",
        "does not inspect a value after its toJSON has replaced it",
        "terminates when an item's toJSON appends to its own array",
        "indents nested collections by the indent option",
        "fails with the path of %s",
        "fails with the path of a cycle and prints shared references inline",
        "fails with the path of collections nested deeper than parse accepts",
        "prints a document stream the reference parser reads back",
        "prints an empty stream as an empty string and forwards the indent option",
        "fails with the document index of an unsupported value",
        "fails for a stream that is not iterable",
    ),
    "effect/test/schema/Schema.test.ts": (
        "key decoding defaults only evaluate the default for an absent key",
        "preserves an encoded undefined when the key is present",
        "preserves undefined when the inner schema decodes a present value to undefined",
    ),
    "effect/test/schema/SchemaAOTCompiler.test.ts": (
        "preserves registered dependencies in both directions without initializing them",
        "replaces dependencies only when explicitly targeted: \u0000",
        "upgrades an interpreted dependency and initializes its compiled operations on first use",
    ),
    "effect/test/schema/TemplateLiteral.test.ts": (
        "uses the same snapshot for decoding and representation after the source parts change",
        "bounds the number of whole-prefix checks independently of the input length",
        "visits each matching state at most once per character",
        "bounds whole-suffix checks when the final number does not match",
        "keeps numeric captures when a number node has no prefix matcher",
        "uses the same numeric splits when selecting record keys",
        "keeps every fixed prefix part when a longer unit requires the fallback",
        "keeps the longest string capture that leaves room for every separator",
        "keeps the longest valid split at each part",
        "agrees with checked parts on numeric spellings and ambiguous splits",
    ),
}
