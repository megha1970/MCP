---
name: pii-audit
description: Use when someone asks where personal data lives, or wants a PII or GDPR overview of their datasets.
---
1. Call `list_datasets`. Skip datasets whose `pii_column_count` is 0.
2. For each remaining dataset, call `describe_dataset` with `pii_only=true`.
3. Call `column_stats` on those PII columns to report fill rate (1 - null_rate).
   Never ask for or print sample values; the tool does not return them by design.
4. Group the answer by dataset: column, type, fill rate.
5. Close with the obvious follow-ups: retention policy, who has access, whether any
   PII column is unused (fill rate near 0) and could be dropped.
