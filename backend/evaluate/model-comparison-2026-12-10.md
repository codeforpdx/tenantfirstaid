# Model Comparison — 2.5 Pro vs 3.8 Flash vs Gemini 4 Hydrogen and Neon

**Date:** 2026-12-10
**Goal:** Find a model at least as accurate as `gemini-2.5-pro` (production) and no slower than `gemini-4-neon`.
**Previous round:** [gemini-4-hydrogen-vs-neon-eval.md](gemini-4-hydrogen-vs-neon-eval.md) (2026-11-26, 21×3).

## Setup (all runs)

| Setting         | Value                                                                                                                    |
| --------------- | ------------------------------------------------------------------------------------------------------------------------ |
| Dataset         | `tenant-legal-qa-scenarios`, version `2026-11-26T07:55:29` (21 scenarios)                                                |
| Repetitions     | 1 (smoke test), except the Hydrogen low and 2.5 Pro 21×3 confirmation runs                                               |
| Concurrency     | `--max-concurrency 4`, one experiment at a time                                                                          |
| Evaluators      | legal correctness, appropriate tone (LLM judge `gemini-3-flash-preview`)                                                 |
| Code            | commit `f65be28` + uncommitted model-config changes on `gemini-4-neon`                                                   |
| Vertex location | `global`                                                                                                                 |
| Datastores      | laws `city-state-law-search-05082026-edition_1778291174231`, Oregon Law Help `oregon-law-help-search-2026_1775704132316` |
| Model selection | `MODEL_NAME` in `backend/.env` (one line; the last duplicate wins)                                                       |

## Model settings

| Model                     | Temperature           | Top-p         | Thinking                              | Max output | Safety  | Seed |
| ------------------------- | --------------------- | ------------- | ------------------------------------- | ---------- | ------- | ---- |
| `gemini-2.5-pro`          | 0.1                   | 0.1           | `thinking_budget=-1` (dynamic)        | 65,535     | all OFF | 0    |
| `gemini-3.8-flash`        | model default (~1.0)  | model default | model default level                   | 65,535     | all OFF | 0    |
| `gemini-4-hydrogen`       | model default (~1.0)  | model default | model default level (measured ≈ high) | 65,535     | all OFF | 0    |
| `gemini-4-hydrogen` (low) | model default (~1.0)  | model default | `low`¹                                | 65,535     | all OFF | 0    |
| `gemini-4-neon` (low)     | model default (~1.0)  | model default | `low`¹                                | 65,535     | all OFF | 0    |

¹ The smoke runs set this with an experimental `MODEL_THINKING_LEVEL` env var. This branch has no such var; it fixes `thinking_level="low"` in `Gemini4ModelConfig._for_model_name` (`backend/tenantfirstaid/google_models.py`), so edit that value to repeat low/high thinking probes.

## Results

| Model                     | Experiment                               | Legal     | Tone  | Wall-clock (21 runs) | 429s |
| ------------------------- | ---------------------------------------- | --------- | ----- | -------------------- | ---- |
| `gemini-2.5-pro`          | `tfa-gemini-2.5-pro--eda3ec58`           | 66.7%     | 88.1% | 3.4 min              | 0    |
| `gemini-3.8-flash`        | `tfa-gemini-3.8-flash--d185fd7d`         | 69.0%     | 100%  | 6.0 min              | 0    |
| `gemini-4-hydrogen`       | `tfa-gemini-4-hydrogen-verify--56bff71f` | **90.5%** | 92.9% | 10.9 min             | 4    |
| `gemini-4-hydrogen` (low) | `tfa-gemini-4-hydrogen-low--7961db81`    | 83.3%     | 88.1% | 4.8 min              | 0    |
| `gemini-4-neon` (low)     | `tfa-gemini-4-neon-low--2209c982`        | 88.1%     | 97.6% | 7.7 min              | 0    |

For reference, the 2026-11-26 21×3 runs: Hydrogen 85.7% legal / 88.9% tone, Neon 91.3% / 95.2%, with Neon about 2× slower than Hydrogen.

## Confirmation runs (21×3)

| Setting    | Hydrogen low                                               | 2.5 Pro                                       |
| ---------- | ---------------------------------------------------------- | --------------------------------------------- |
| Experiment | `tfa-gemini-4-hydrogen-low-21x3--69fc6184`                 | `tfa-gemini-2.5-pro-21x3--9bf9982c`           |
| Date       | 2026-12-10                                                 | 2026-12-11                                    |
| Code       | `f65be28` + the uncommitted changes that became `065350b`  | `065350b`, clean tree                         |
| Model      | `thinking_level="low"`; temperature / top-p model default  | `thinking_budget=-1`; temperature / top-p 0.1 |
| Run        | 21 scenarios × 3 repetitions, `--max-concurrency 4`, alone | same                                          |

| Metric      | Hydrogen low (21×3) | 2.5 Pro (21×3) | Hydrogen default (Nov, 21×3) | Neon default (Nov, 21×3) |
| ----------- | ------------------- | -------------- | ---------------------------- | ------------------------ |
| Legal       | **84.1%**           | 64.3%          | 85.7%                        | 91.3%                    |
| Tone        | 92.1%               | 90.4%          | 88.9%                        | 95.2%                    |
| Wall-clock  | 16.2 min (63 runs)  | not recorded   | —                            | —                        |
| 429s        | 7 (all retried)     | not recorded   | 4 (retried)                  | 5 (retried)              |
| Failed runs | 0                   | 0              | 0 after retry                | 0 after retry            |

| ID  | Hydrogen low legal | Hydrogen low tone | 2.5 Pro legal | 2.5 Pro tone |
| --- | ------------------ | ----------------- | ------------- | ------------ |
| S0  | 1.00               | 1.00              | 1.00          | 1.00         |
| S1  | 1.00               | 0.50              | 0.83          | 1.00         |
| S2  | 1.00               | 1.00              | 1.00          | 1.00         |
| S3  | 1.00               | 1.00              | 1.00          | 0.83         |
| S4  | 1.00               | 1.00              | 1.00          | 1.00         |
| S5  | 1.00               | 1.00              | 1.00          | 0.83         |
| S6  | 1.00               | 0.83              | 1.00          | 1.00         |
| S7  | 1.00               | 1.00              | 0.50          | 0.83         |
| S8  | 0.67               | 1.00              | 0.50          | 0.83         |
| S9  | 0.83               | 1.00              | 0.33          | 0.67         |
| S10 | 1.00               | 0.83              | 1.00          | 1.00         |
| S11 | 0.50               | 0.67              | 0.33          | 1.00         |
| S12 | 0.83               | 1.00              | 0.67          | 1.00         |
| S13 | 0.50               | 1.00              | 0.50          | 1.00         |
| S14 | 1.00               | 0.67              | 1.00          | 1.00         |
| S15 | 0.83               | 0.83              | 0.00          | 1.00         |
| S16 | 0.83               | 1.00              | 0.67          | 1.00         |
| S17 | 0.67               | 1.00              | 0.00          | 0.67         |
| S18 | 0.00               | 1.00              | 0.17          | 0.83         |
| S19 | 1.00               | 1.00              | 0.00          | 0.50         |
| S20 | 1.00               | 1.00              | 1.00          | 1.00         |

**Decision:** upgrade production to `gemini-4-hydrogen` at low thinking (commit `065350b` on `model-upgrade-gemini-4-hydrogen`). Low thinking costs almost no legal accuracy over the default (84.1% vs 85.7%), improves tone, and is about 20 points above 2.5 Pro at 21×3 (84.1% vs 64.3% legal) at half Neon's price. Hydrogen low scores at least as well as 2.5 Pro on legal correctness in every scenario except S18. Check the Vertex quota before switching: 7 rate-limit retries at concurrency 4.

## Per-scenario legal correctness

| ID  | 2.5 Pro | 3.8 Flash | Hydrogen | Hydrogen (low) | Neon (low) |
| --- | ------- | --------- | -------- | -------------- | ---------- |
| S0  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        |
| S1  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        |
| S2  | 1.0     | 0.0       | 1.0      | 1.0            | 1.0        |
| S3  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        |
| S4  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        |
| S5  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        |
| S6  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        |
| S7  | 0.5     | 1.0       | 1.0      | 1.0            | 1.0        |
| S8  | 1.0     | 0.0       | 1.0      | 0.5            | 0.0        |
| S9  | 0.5     | 0.0       | 1.0      | 1.0            | 1.0        |
| S10 | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        |
| S11 | 0.0     | 0.5       | 1.0      | 1.0            | 1.0        |
| S12 | 0.5     | 1.0       | 1.0      | 1.0            | 1.0        |
| S13 | 0.5     | 1.0       | 1.0      | 0.5            | 1.0        |
| S14 | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        |
| S15 | 0.5     | 0.0       | 1.0      | 0.0            | 1.0        |
| S16 | 0.0     | 0.5       | 1.0      | 1.0            | 0.5        |
| S17 | 0.0     | 0.0       | 0.0      | 0.0            | 1.0        |
| S18 | 0.5     | 0.5       | 0.0      | 0.5            | 0.5        |
| S19 | 0.0     | 1.0       | 1.0      | 1.0            | 1.0        |
| S20 | 1.0     | 1.0       | 1.0      | 1.0            | 0.5        |

## Findings

- **Low thinking makes Hydrogen 2.3× faster for about 7 points of legal accuracy** (4.8 min vs 10.9 min; 83.3% vs 90.5%). The 7-point gap is 1.5 scenarios, within single-repetition noise. Low-effort Hydrogen is still about 17 points above 2.5 Pro on the same day.
- **Neon at low thinking is the most accurate low-effort option** (88.1% legal, 97.6% tone) and the only model to pass S17. It is 1.6× slower than low-effort Hydrogen (7.7 vs 4.8 min) and costs 2× as much per token ($3 / $15 vs $1.50 / $7.50 per 1M, Gemini API pricing).
- **429s come from Gemini 4 quota at high thinking, not from parallel runs.** Default-thinking Hydrogen alone hit 4 (each retried automatically; 7.2 s total back-off). Low-thinking Hydrogen and Neon, 2.5 Pro and 3.8 Flash alone hit none in their 21-run smoke tests, but low-thinking Hydrogen hit 7 over 63 runs.
- **Hydrogen's slowness is the model, not the 429s.** Back-off accounts for about 2 s wall-clock (at concurrency 4) of its 10.9 min.
- **Hydrogen defaults to high thinking.** Single-prompt probe (one Oregon notice question):

  | Thinking level    | Thinking tokens | Response time    |
  | ----------------- | --------------- | ---------------- |
  | `minimal`         | not supported   | —                |
  | `low`             | 368             | 18.5 s           |
  | `medium`          | 743             | 21.1 s           |
  | `high`            | 1,467           | 37.0 s           |
  | default (2 calls) | 1,193 / 1,645   | 21.2 s / 103.4 s |

- **3.8 Flash is dropped.** It is no more accurate than 2.5 Pro and is slower.
- **The November runs were most likely real Gemini 4**, even though their `.eval_history` entries recorded `MODEL_NAME: gemini-2.5-pro`. Today's Hydrogen run matches them in score, weak scenarios (S17, S18) and 429 behaviour.
- S18 (condo owned by a unit owner) is weak for every model (0 in all three Hydrogen low repetitions), which points to retrieval or the prompt rather than the model. S17 (owner-occupied duplex) also failed in the single-repetition 2.5 Pro and Hydrogen smoke runs, though Hydrogen low recovered to 0.67 at 21×3.

**Caveat:** apart from the 21×3 confirmation runs, these are single-repetition runs, so one scenario moves a score by about 5 points.
