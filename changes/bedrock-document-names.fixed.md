- `ai.amazon_bedrock`: documents with the same name in one conversation, such as two `report.pdf` or a
  `report.pdf` and a `report.csv`, are sent as `report` and `report (2)`, and names over 200
  characters are cut. Bedrock rejects a request with a repeated or longer name
  ([Effect-TS/effect#12266](https://github.com/Effect-TS/effect/pull/12266)).
