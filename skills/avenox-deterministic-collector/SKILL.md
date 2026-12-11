---
name: avenox-deterministic-collector
description: Implements the Grunt vs Judgment architecture from Avenox-Hermes notes. Enforces deterministic data collection via scripts/tools without LLM tokens, followed by structured Grunt filtering and capped synthesis for Judgment models.
---

# Avenox Deterministic Collector & Fleet Architecture Skill

This skill enforces separation between deterministic data retrieval, lightweight parsing (Grunt), and deep synthesis (Judgment).

## Axiom: "The cheapest model call is the one you never make."

Using LLMs to fetch or scrape data causes:
- Inconsistent and non-reproducible outputs.
- Silent omissions of endpoints or fields.
- Token waste and high latency.
- Hallucinated values when APIs return empty arrays.

---

## 3-Tier Pipeline Architecture

```
1. Script (Deterministic)  -> Python/curl/jq pulls APIs, normalizes, writes immutable snapshot
2. Grunt (Mechanical LLM)  -> Filters noise, scores candidates, prepares structured JSON hand-off
3. Judgment (Heavy Model)   -> Reads hand-off package, synthesizes strategy and editorial direction
```

### Tier 1: Deterministic Collection (`collect.py`)
- Always execute collection via deterministic scripts (Python, curl, jq).
- Write raw output to timestamped files: `snapshots/<YYYY-MM-DD-HHMMSS>.json`.
- Missing fields or empty arrays must NEVER be populated with guesses; store `null` or record in `unresolved_endpoints`.

### Tier 2: Grunt Hand-Off Schema
The mechanical tier must communicate with the judgment tier using a strict JSON schema:

```json
{
  "scan_summary": {
    "total_evaluated": 415,
    "filtered_out": 390,
    "surviving_candidates": 25
  },
  "top_signals": [
    {
      "id": "item-01",
      "metric": "value",
      "verbatim_evidence": "exact quote or raw number",
      "source_url_or_path": "path/to/snapshot"
    }
  ],
  "ambiguities": [
    "borderline cases that grunt refused to arbitrate"
  ]
}
```

- **Cap Rule:** Always cap signals delivered to Judgment (e.g. max 10 items). Never flood the reasoning model with unfiltered raw data.
- **Empty Hand-off Rule:** If Grunt discovers 0 relevant signals, the pipeline MUST HALT silently. Never invoke the Judgment model on empty input (prevents fabricated reports).

### Tier 3: Context Refinery
When using heavy reasoning models:
- Position them as **Refineries**, not simple executors.
- Output format:
  1. `Verified Findings` (claim + exact verification method)
  2. `Hypotheses` (unverified possibilities, strictly labeled)
  3. `Contradictions` (conflicts across data sources)
  4. `Unknowns` (questions that could not be answered from data)
