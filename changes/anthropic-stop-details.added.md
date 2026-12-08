- `ai.anthropic`: finish parts from `generate_text` and `stream_text` carry Anthropic's refusal
  category and explanation in `metadata["anthropic"]["stopDetails"]`, `None` when Anthropic
  sends none ([Effect-TS/effect#11166](https://github.com/Effect-TS/effect/pull/11166)).
