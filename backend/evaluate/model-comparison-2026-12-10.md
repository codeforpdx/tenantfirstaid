# Model Comparison — 2.5 Pro vs 3.8 Flash vs Gemini 4 Hydrogen, Neon, and Gemini Helium

**Date:** 2026-12-10 (updated 2026-12-21 with `gemini-helium`)
**Goal:** Find a model at least as accurate as `gemini-2.5-pro` (production) and no slower than `gemini-4-neon`.

## Setup (all runs)

| Setting         | Value                                                                                                                    |
| --------------- | ------------------------------------------------------------------------------------------------------------------------ |
| Dataset         | `tenant-legal-qa-scenarios`, version `2026-11-26T07:55:29` (21 scenarios)                                                |
| Repetitions     | 1 (smoke test), except the 21×3 confirmation runs                                                                        |
| Concurrency     | `--max-concurrency 4`, one experiment at a time                                                                          |
| Evaluators      | legal correctness, appropriate tone (LLM judge `gemini-3-flash-preview`)                                                 |
| Code            | 2026-12-10 runs: `f65be28` + uncommitted model-config changes (and `065350b` for 2.5 Pro 21×3); 2026-12-21 Helium runs: `744c9a0` + temporary `gemini-helium` config in `google_models.py` |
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
| `gemini-helium`           | model default (~1.0)  | model default | model default level (measured ≈ high) | 65,535     | all OFF | 0    |
| `gemini-helium` (low)     | model default (~1.0)  | model default | `low`¹                                | 65,535     | all OFF | 0    |

¹ The 2026-12-10 low-thinking smoke runs used an experimental `MODEL_THINKING_LEVEL` env var, and the 2026-12-21 Helium low/default runs temporarily edited `thinking_level` in `backend/tenantfirstaid/google_models.py`. This branch has no `MODEL_THINKING_LEVEL` env var; `GeminiHeliumModelConfig._for_model_name` fixes `thinking_level="medium"`.

## Smoke test results (21×1)

| Model                     | Experiment                               | Legal     | Tone  | Wall-clock (21 runs) | 429s |
| ------------------------- | ---------------------------------------- | --------- | ----- | -------------------- | ---- |
| `gemini-2.5-pro`          | `tfa-gemini-2.5-pro--eda3ec58`           | 66.7%     | 88.1% | 3.4 min              | 0    |
| `gemini-3.8-flash`        | `tfa-gemini-3.8-flash--d185fd7d`         | 69.0%     | 100%  | 6.0 min              | 0    |
| `gemini-4-hydrogen`       | `tfa-gemini-4-hydrogen-verify--56bff71f` | **90.5%** | 92.9% | 10.9 min             | 4    |
| `gemini-4-hydrogen` (low) | `tfa-gemini-4-hydrogen-low--7961db81`    | 83.3%     | 88.1% | 4.8 min              | 0    |
| `gemini-4-neon` (low)     | `tfa-gemini-4-neon-low--2209c982`        | 88.1%     | 97.6% | 7.7 min              | 0    |
| `gemini-helium`           | `tfa-gemini-helium--8c48f93b`            | 81.0%     | 90.5% | 3.6 min              | 0²   |
| `gemini-helium` (low)     | `tfa-gemini-helium-low--9697a092`        | 85.7%     | 90.5% | **3.0 min**          | 0    |

² 1 transient `503 UNAVAILABLE` retried automatically in 1.0 s; 0 failed runs.

For reference, the earlier 2026-11-26 21×3 runs (`tfa-gemini-4-hydrogen-21x3--7cf9982c` / `tfa-gemini-4-neon-21x3--b30698d7`, with 429 retries): Hydrogen 85.7% legal / 88.9% tone (46s median), Neon 91.3% / 95.2% (98s median, ~2× slower).

## Confirmation runs (21×3)

| Setting    | Helium default                                             | Helium low                                                 | Hydrogen low                                               | 2.5 Pro                                       |
| ---------- | ---------------------------------------------------------- | ---------------------------------------------------------- | ---------------------------------------------------------- | --------------------------------------------- |
| Experiment | `tfa-gemini-helium-21x3--107ef386`                         | `tfa-gemini-helium-low-21x3--b1fa2989`                     | `tfa-gemini-4-hydrogen-low-21x3--69fc6184`                 | `tfa-gemini-2.5-pro-21x3--9bf9982c`           |
| Date       | 2026-12-21                                                 | 2026-12-21                                                 | 2026-12-10                                                 | 2026-12-11                                    |
| Code       | `744c9a0` + `gemini-helium` (`thinking_level=None`)        | `744c9a0` + `gemini-helium` (`thinking_level="low"`)       | `f65be28` + the uncommitted changes that became `065350b`  | `065350b`, clean tree                         |
| Model      | `thinking_level=None`; temperature / top-p model default   | `thinking_level="low"`; temperature / top-p model default  | `thinking_level="low"`; temperature / top-p model default  | `thinking_budget=-1`; temperature / top-p 0.1 |
| Run        | 21 scenarios × 3 repetitions, `--max-concurrency 4`, alone | same                                                       | same                                                       | same                                          |

| Metric      | Helium default (21×3) | Helium low (21×3) | Hydrogen low (21×3) | 2.5 Pro (21×3) | Hydrogen default (Nov, 21×3) | Neon default (Nov, 21×3) |
| ----------- | --------------------- | ----------------- | ------------------- | -------------- | ---------------------------- | ------------------------ |
| Legal       | **93.7%**             | 86.5%             | 84.1%               | 64.3%          | 85.7%                        | 91.3%                    |
| Tone        | **97.6%**             | 95.1%             | 92.1%               | 90.4%          | 88.9%                        | 95.2%                    |
| Wall-clock  | 11.1 min (63 runs)    | **8.8 min** (63 runs) | 16.2 min (63 runs)  | not recorded   | —                            | —                        |
| 429s        | 3 (all retried)       | 1 (retried)       | 7 (all retried)     | not recorded   | 4 (retried)                  | 5 (retried)              |
| Failed runs | 0                     | 0                 | 0                   | 0              | 0 after retry                | 0 after retry            |

| ID  | Helium default legal | Helium default tone | Helium low legal | Helium low tone | Hydrogen low legal | Hydrogen low tone | 2.5 Pro legal | 2.5 Pro tone |
| --- | -------------------- | ------------------- | ---------------- | --------------- | ------------------ | ----------------- | ------------- | ------------ |
| S0  | 1.00                 | 1.00                | 1.00             | 1.00            | 1.00               | 1.00              | 1.00          | 1.00         |
| S1  | 1.00                 | 1.00                | 0.83             | 0.63            | 1.00               | 0.50              | 0.83          | 1.00         |
| S2  | 1.00                 | 1.00                | 1.00             | 1.00            | 1.00               | 1.00              | 1.00          | 1.00         |
| S3  | 1.00                 | 1.00                | 1.00             | 1.00            | 1.00               | 1.00              | 1.00          | 0.83         |
| S4  | 1.00                 | 1.00                | 1.00             | 1.00            | 1.00               | 1.00              | 1.00          | 1.00         |
| S5  | 1.00                 | 1.00                | 1.00             | 1.00            | 1.00               | 1.00              | 1.00          | 0.83         |
| S6  | 1.00                 | 1.00                | 1.00             | 1.00            | 1.00               | 0.83              | 1.00          | 1.00         |
| S7  | 1.00                 | 1.00                | 1.00             | 1.00            | 1.00               | 1.00              | 0.50          | 0.83         |
| S8  | 0.67                 | 0.83                | 0.33             | 1.00            | 0.67               | 1.00              | 0.50          | 0.83         |
| S9  | 1.00                 | 1.00                | 1.00             | 1.00            | 0.83               | 1.00              | 0.33          | 0.67         |
| S10 | 1.00                 | 1.00                | 1.00             | 1.00            | 1.00               | 0.83              | 1.00          | 1.00         |
| S11 | 1.00                 | 1.00                | 1.00             | 0.83            | 0.50               | 0.67              | 0.33          | 1.00         |
| S12 | 1.00                 | 1.00                | 0.67             | 1.00            | 0.83               | 1.00              | 0.67          | 1.00         |
| S13 | 1.00                 | 1.00                | 1.00             | 1.00            | 0.50               | 1.00              | 0.50          | 1.00         |
| S14 | 1.00                 | 1.00                | 1.00             | 0.67            | 1.00               | 0.67              | 1.00          | 1.00         |
| S15 | 1.00                 | 1.00                | 0.83             | 1.00            | 0.83               | 0.83              | 0.00          | 1.00         |
| S16 | 1.00                 | 1.00                | 0.83             | 1.00            | 0.83               | 1.00              | 0.67          | 1.00         |
| S17 | 1.00                 | 1.00                | 0.00             | 1.00            | 0.67               | 1.00              | 0.00          | 0.67         |
| S18 | 0.00                 | 1.00                | 0.83             | 1.00            | 0.00               | 1.00              | 0.17          | 0.83         |
| S19 | 1.00                 | 1.00                | 0.83             | 0.83            | 1.00               | 1.00              | 0.00          | 0.50         |
| S20 | 1.00                 | 0.67                | 1.00             | 1.00            | 1.00               | 1.00              | 1.00          | 1.00         |

**Decision:** upgrade production to `gemini-helium` at `thinking_level="medium"` (superseding the earlier `gemini-4-hydrogen` low-thinking selection). In 21×3 confirmation runs, `gemini-helium` outperformed every other tested family at both ends of the thinking range — **93.7% legal / 97.6% tone** at default (≈ high, 11.1 min for 63 runs, 3 retried 429s) and **86.5% legal / 95.1% tone** at `low` (8.8 min, 1 retried 429) — compared to `gemini-4-hydrogen` low (84.1% / 92.1%, 16.2 min, 7 retried 429s) and `gemini-2.5-pro` (64.3% / 90.4%). In live staging testing, default thinking felt noticeably slower because it defaults to high thinking (~3,245 reasoning tokens / 19.5 s in single-prompt probing) and triggers extra sequential RAG rounds (2.71 LLM calls/question vs 2.00 at `low`). Pinning `thinking_level="medium"` targets the latency/accuracy sweet spot between `low` and default (496 reasoning tokens / 4.3 s in single-prompt probing).

## Per-scenario legal correctness (21×1 smoke runs)

| ID  | 2.5 Pro | 3.8 Flash | Hydrogen | Hydrogen (low) | Neon (low) | Helium | Helium (low) |
| --- | ------- | --------- | -------- | -------------- | ---------- | ------ | ------------ |
| S0  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S1  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 0.5          |
| S2  | 1.0     | 0.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S3  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S4  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S5  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S6  | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S7  | 0.5     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S8  | 1.0     | 0.0       | 1.0      | 0.5            | 0.0        | 1.0    | 0.5          |
| S9  | 0.5     | 0.0       | 1.0      | 1.0            | 1.0        | 1.0    | 0.5          |
| S10 | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S11 | 0.0     | 0.5       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S12 | 0.5     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S13 | 0.5     | 1.0       | 1.0      | 0.5            | 1.0        | 1.0    | 1.0          |
| S14 | 1.0     | 1.0       | 1.0      | 1.0            | 1.0        | 0.0    | 1.0          |
| S15 | 0.5     | 0.0       | 1.0      | 0.0            | 1.0        | 0.0    | 1.0          |
| S16 | 0.0     | 0.5       | 1.0      | 1.0            | 0.5        | 1.0    | 1.0          |
| S17 | 0.0     | 0.0       | 0.0      | 0.0            | 1.0        | 0.0    | 0.0          |
| S18 | 0.5     | 0.5       | 0.0      | 0.5            | 0.5        | 0.0    | 1.0          |
| S19 | 0.0     | 1.0       | 1.0      | 1.0            | 1.0        | 1.0    | 1.0          |
| S20 | 1.0     | 1.0       | 1.0      | 1.0            | 0.5        | 1.0    | 0.5          |

## Findings

- **Helium beats Hydrogen across the board, but default thinking feels slow in live chat.** In 21×3 confirmation, `gemini-helium` (default) reached **93.7% legal / 97.6% tone** in **11.1 min** (3 retried 429s, 5.6 s back-off) and `gemini-helium` (low) reached **86.5% / 95.1%** in **8.8 min** (1 retried 429) — both faster and more accurate than low-thinking Hydrogen (84.1% / 92.1%, 16.2 min). However, eval wall-clock includes 126 judge calls; in live chat without a judge step, default thinking's extra sequential RAG calls (171 LLM calls across 63 scenarios = 2.71/question vs 2.00 on `low`) and deep thinking (~3.2k tokens) add noticeable wait time before the visible answer streams. Single-prompt probing puts `medium` at 496 reasoning tokens / 4.3 s (vs 278 / 2.7 s for `low` and 3,245 / 19.5 s for default).
- **Low thinking makes Hydrogen 2.3× faster for about 7 points of legal accuracy** in smoke runs (4.8 min vs 10.9 min; 83.3% vs 90.5%). Low-effort Hydrogen was still about 20 points above 2.5 Pro at 21×3 (84.1% vs 64.3%).
- **Neon at low thinking** scored 88.1% legal / 97.6% tone in its smoke run (7.7 min), at 2× Hydrogen's token price ($3 / $15 vs $1.50 / $7.50 per 1M, Gemini API pricing).
- **429s come from Vertex AI quota under high thinking / sustained load, not from parallel experiments.** Over 63 runs at concurrency 4, Helium default hit 3 (retried, 5.6 s back-off), Helium low hit 1 (retried, 1.6 s), and Hydrogen low hit 7.
- **Both Hydrogen and Helium default to high thinking, but Helium generates tokens much faster.** Single-prompt probe (one Oregon notice question):

  | Thinking level    | Helium tokens | Helium time | Hydrogen tokens | Hydrogen time    |
  | ----------------- | ------------- | ----------- | --------------- | ---------------- |
  | `minimal`         | 0             | 2.4 s       | not supported   | —                |
  | `low`             | 278           | 2.7 s       | 368             | 18.5 s           |
  | `medium`          | 496           | 4.3 s       | 743             | 21.1 s           |
  | `high`            | 2,097         | 13.8 s      | 1,467           | 37.0 s           |
  | default (1–2 calls) | 3,245       | 19.5 s      | 1,193 / 1,645   | 21.2 s / 103.4 s |

- **3.8 Flash is dropped.** It is no more accurate than 2.5 Pro and is slower.
- **The November runs were most likely real Gemini 4**, even though their `.eval_history` entries recorded `MODEL_NAME: gemini-2.5-pro`. The 2026-12-10 Hydrogen run matches them in score, weak scenarios (S17, S18) and 429 behaviour.
- **S17 & S18 remain the main hard scenarios.** S17 (owner-occupied duplex) jumped to 1.00 (3/3) on Helium default (vs 0.00 on Helium low and 0.67 on Hydrogen low). S18 (condo owned by a unit owner) scored 0.00 on Helium default and Hydrogen low, though Helium low unexpectedly reached 0.83 (two 1.0s, one 0.5) — worth investigating in retrieval/prompt tuning separately.

**Caveat:** apart from the 21×3 confirmation runs, the smoke runs are single-repetition, so one scenario moves a score by about 5 points.
