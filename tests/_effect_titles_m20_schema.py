"""Effect 4.1.7 test titles not ported yet (milestone M20, the move from Effect 4.1.5):
schemas, config and generated schema code.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/Config.test.ts": ("keeps ConfigError message readable after cause replacement",),
    "effect/test/crypto/Schema.test.ts": (
        "generates the same key schemas from their persisted algorithms",
    ),
    "effect/test/schema/SchemaAST.test.ts": (
        "bounds property reads when many encoded suspended fields share one schema",
        "decodes shallow input through a deeply nested encoded suspended field",
        "does not restore a discarded encoding check deeper in a recursive field",
        "keeps unused alternatives lazy when projecting a recursive union",
        "preserves an encoded-side check when reprojecting the type of a flipped schema",
        "preserves annotations on a flipped suspended schema",
        "preserves parser direction at each level of a recursive encoded field",
        "preserves recursive references through an already encoded field",
        "projects an already encoded suspended field when projecting its parent",
        "projects the type parameter of a contextual declaration",
        "projects type-side checks independently of earlier calls to toEncoded",
        "shares the encoded projection of an optional field with the type of its flip",
        "toType reuses the encoded AST of a recursive schema",
    ),
    "effect/test/schema/representation/codegen.annotations.test.ts": (
        "generates isPattern and Option without attaching printers to either built-in",
        "prefers live overrides on built-ins, including an explicitly removed callback",
        "prints the date bound recorded when the check was created",
        "validates built-in payloads and schema arguments at their document paths",
    ),
    "effect/test/schema/representation/codegen.test.ts": ("Chunk",),
    "effect/test/schema/toEquivalence.test.ts": ("compiles a shared nested schema once",),
    "effect/test/schema/toJsonSchemaDocument.test.ts": (
        "exports a recursive schema with renamed keys and an encoded identifier",
        "reuses the decoded definition referenced by children of an encoded schema",
        "shares a definition for direct and suspended fields through nested key renames",
        "shares a recursive definition between toEncoded and toType of flip",
        "shares a recursive definition when its structural check survives projection",
    ),
}
