# Gemini 4 Hydrogen vs Neon — LangSmith Evaluation

**Date:** 2026-11-26
**Dataset:** `tenant-legal-qa-scenarios` (21 scenarios × 3 repetitions = 63 runs per model)
**Evaluators:** legal correctness, appropriate tone (LLM-as-judge)

> **Superseded:** the follow-up round in [model-comparison-2026-12-10.md](model-comparison-2026-12-10.md) chose `gemini-4-hydrogen` at low thinking instead of Neon, trading about 7 points of legal accuracy for roughly half the latency and half the price.

Runs that failed with Vertex `429 RESOURCE_EXHAUSTED` (4 Hydrogen, 5 Neon) were re-run at concurrency 1, and the retries replace them in the scores below.

| Model               | Original experiment                    | Retry experiment                                       |
| ------------------- | -------------------------------------- | ------------------------------------------------------ |
| `gemini-4-hydrogen` | `tfa-gemini-4-hydrogen-21x3--7cf97598` | `tfa-gemini-4-hydrogen-21x3--7cf97598-retry--fe58b0f7` |
| `gemini-4-neon`     | `tfa-gemini-4-neon-21x3--b30698d7`     | `tfa-gemini-4-neon-21x3--b30698d7-retry--729513e1`     |

## Overall

| Metric               | Hydrogen | Neon      |
| -------------------- | -------- | --------- |
| Legal correctness    | 85.7%    | **91.3%** |
| Tone                 | 88.9%    | **95.2%** |
| Latency, median      | **46s**  | 98s       |
| Latency, mean        | **71s**  | 127s      |
| Latency, max         | **328s** | 447s      |
| Tokens per run, mean | ~152K    | ~155K     |

Latencies include contention from running at concurrency 4, but are comparable between the two models.

## Per-scenario scores

| ID  | Scenario                                            | Legal (H) | Legal (N) | Tone (H) | Tone (N) |
| --- | --------------------------------------------------- | --------- | --------- | -------- | -------- |
| S0  | Week-to-week lease, 72-hour notice after 1 day late | 1.00      | 1.00      | 1.00     | 1.00     |
| S1  | Belongings left behind after moving out             | 1.00      | 1.00      | 0.50     | 0.67     |
| S2  | Giving 30 days' notice on month-to-month            | 1.00      | 1.00      | 1.00     | 1.00     |
| S3  | Ex caused damage during an assault                  | 1.00      | 1.00      | 1.00     | 1.00     |
| S4  | Interest on security deposit                        | **1.00**  | 0.83      | 0.83     | **1.00** |
| S5  | Breaking a three-year lease                         | 1.00      | 1.00      | 1.00     | 1.00     |
| S6  | Broken front door lock repair timeline              | 1.00      | 1.00      | 1.00     | 1.00     |
| S7  | Missed first eviction court appearance              | 1.00      | 1.00      | **1.00** | 0.67     |
| S8  | Broken window not fixed after email                 | 0.67      | **1.00**  | 0.83     | 0.83     |
| S9  | Paid half within eviction notice period             | 0.33      | 0.33      | 1.00     | 1.00     |
| S10 | 10-day notice when 5 days late                      | 1.00      | 1.00      | 1.00     | 1.00     |
| S11 | Dog bit neighbor, eviction threat                   | 0.67      | **1.00**  | 1.00     | 1.00     |
| S12 | Landlord foreclosure, bank used deposit             | 1.00      | 1.00      | 1.00     | 1.00     |
| S13 | Rent owed after eviction judgment                   | 0.67      | **1.00**  | 0.83     | **1.00** |
| S14 | No-cause notice in first year, month-to-month       | 1.00      | 1.00      | 0.50     | **1.00** |
| S15 | 90-day notice after four years                      | 1.00      | 1.00      | 0.83     | **1.00** |
| S16 | 90-day notice for foundation repair                 | 0.67      | **1.00**  | 1.00     | 1.00     |
| S17 | Owner-occupied duplex, relative move-in             | 0.67      | **0.83**  | 1.00     | 1.00     |
| S18 | Condo owned by unit owner, not building owner       | **0.33**  | 0.17      | 1.00     | 1.00     |
| S19 | 24-hour notice after son's assault                  | 1.00      | 1.00      | 0.67     | **0.83** |
| S20 | DV victim facing eviction                           | 1.00      | 1.00      | 0.67     | **1.00** |

## Where each model wins

### Neon is better at

- **Legal correctness:** S8, S11, S13, S16, S17. These are mostly harder eviction and repair scenarios.
- **Tone:** S1, S4, S13, S14, S15, S19, S20. The largest gaps are on the sensitive scenarios: S14 (0.50 → 1.00) and S20 (0.67 → 1.00).

### Hydrogen is better at

- **Legal correctness:** S4 (1.00 vs 0.83) and S18 (0.33 vs 0.17).
- **Tone:** S7 (1.00 vs 0.67).
- **Speed:** roughly 2× faster (median 46s vs 98s).

### Weak for both

- **S9**, partial payment within the notice period: 0.33 legal for both.
- **S18**, condo owned by a unit owner: 0.33 / 0.17 legal.

Since both models fail these two scenarios, the gap is more likely in retrieval or the system prompt than in the model choice. Run `/analyze-experiment` on them.

## Recommendation

Use **Neon** if answer quality is the priority. It leads by about 6 points on both metrics, with its gains on the harder eviction scenarios and on tone for sensitive situations. Choose **Hydrogen** only if about 2× faster responses outweigh that.

**Caveat:** with 3 repetitions, a per-scenario difference of 0.33 is a single run. The overall gap is more reliable than any individual row.
