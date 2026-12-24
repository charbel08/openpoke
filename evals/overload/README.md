# When does a longer roster break routing?

Measure the first handoff in OpenPoke. Give the interaction agent the **same request, conversation and
owner** at 5, 10, 25, 50, 100, 250, 500 and 1,000 workers. Grow the list by inserting other workers,
preserving the previous roster's order and the owner's percentile. Execution stops at dispatch.

The primary model outcome is the paired drop in correct handoffs on returning tasks with `full`, relative
to the smallest roster. Inspect `oracle-only` alongside it. Failure with the owner alone suggests the
request or the routing policy may already be difficult. Report new tasks separately to catch false reuse.

## Reproduce the free pilot

From the repository root with the [eval dependencies](../README.md#run-offline) installed, run

```bash
python -m evals.overload offline --conditions reference low high
python -m evals.overload report evals/results/overload
```

This scores **owner inclusion** at K = 10 for 12 synthetic returning tasks, three roster seeds, eight
sizes, three conditions and five methods (4,320 trials). Full visibility guarantees inclusion. At N ≤ K,
every shortlist contains every worker. At N = 1,000 in the reference condition, BM25 on names and prior
instructions includes the owner in 58.3% of trials. The estimated drop from N = 5 is 41.7 percentage points
(95% paired interval 16.7–66.7). The small number of distinct tasks makes that interval wide.

![Expected top-10 owner inclusion by roster size for the reference, low and high interference conditions](example/curves.svg)

[Curve data](example/curves.csv) · [Paired comparisons](example/contrasts.csv)

These are retrieval results. Measuring the interaction agent's **choice** requires the live mode below.

## Measure routing

Set `OPENROUTER_API_KEY`, a model ID in `MODEL`, a total dollar budget in `CAP` and a conservative
per-call dollar bound in `BOUND`. Account for the largest prompt and output. The following preview
does no I/O with the provider. Remove `--dry-run` to spend from the budget.

```bash
python -m evals.overload live --out evals/results/routing-dev \
  --model "$MODEL" --cap "$CAP" --max-call-cost "$BOUND" \
  --methods full oracle-only oracle-random oracle-hard padded \
  --conditions reference high --seeds 0 1 2 --repeats 2 --dry-run
```

For a small check, use `--cases bakery --sizes 5 1000 --seeds 0 --repeats 1`. Live defaults to
`full`, one seed, one model draw, four parallel jobs and the reference condition. Each repeat freezes the
inputs and redraws the model response. Each seed changes the roster and rotates the target position.
Methods and sizes are interleaved within each case. The interaction loop uses its regular renderer and
dispatch tools, a temporary registry of **all** N workers and stubbed execution. A model can name an
unlisted worker. The grader checks the whole registry, and the runner verifies the names actually shown.

The [shared runner](../README.md#compare-model-decisions) reserves the bound before each provider call,
including retries. Unknown charges count at the bound. The cap depends on that bound being conservative.
Rerun the same command to resume or raise the cap. Inspect charges before clearing a stale `.pending`
marker after interruption. Use a fresh output directory for changes to code, inputs, model or plan.

## What changes in a trial?

[Scenarios](scenarios.json) specify one previous handoff per returning task and nine plausible near
misses per task. The dev split has 12 returns and three new tasks. The separate public `--split test`
has four returns and one new task. Freeze choices on dev before using it. Both are small synthetic
stress tests. Background names and requests use repeated templates, especially at 1,000 workers.
The labels encode the intended thread, and some misleading names can make the owner ambiguous.
Use the [chronological replay](../README.md#choose-a-replay) as an external check.

Each `--conditions` value changes one factor from `reference`. Include `reference` to get paired
comparisons at fixed N. Use `--cases` to restrict a run to scenario IDs.

| Condition | Intervention |
|---|---|
| `reference` | Implicit follow-up, short context, descriptive title, two planted near misses and a 90–120 day old owner. The owner rotates over five percentiles across cases and seeds. |
| `low`, `high` | Replace matched slots with zero or up to nine near misses. High has four at N = 5 and nine thereafter. Use N ≥ 10 for a constant nine. |
| `pos0`, `pos25`, `pos50`, `pos75`, `pos100` | Move the owner to the indicated percentile, leaving all other workers in order. |
| `shuffle` | Reorder distractors on each side of the owner. |
| `explicit`, `paraphrase`, `contextual` | Change only the user's wording, including follow-ups requiring context. |
| `generic`, `misleading` | Rename the same owner while preserving the earlier instruction. |
| `recent` | Move the owner's last request to within two hours, making it the most recent. Only recency ranking sees the timestamp. |
| `long` | Prepend 28 unrelated exchanges, keeping the relevant context next to the request. |

The interaction agent sees the conversation, user request and listed **names**. Timestamps and earlier
worker instructions are available to selectors only. Some interventions leave a method's input unchanged,
such as `recent` with `full`, or moving the owner before a BM25 sort. Check `same_inputs` in the paired
results. Differences on identical inputs reflect sampling noise. A seed or repeat adds no new independent task.

## Controls

| `--methods` | What appears in the prompt |
|---|---|
| `full` | All N workers in their original order. |
| `random`, `recency` | A uniform sample or the K most recent workers. |
| `names`, `bm25` | BM25 on titles, or titles plus earlier instructions. Only the current message is the query. |
| `embedding` | Cosine similarity of the query to each title. Supply `--vectors FILE`, a local JSON map from each exact query and name to a nonzero vector of common dimension. |
| `oracle-only` | Just the correct owner. |
| `oracle-random` | The owner and K − 1 random others, preserving the owner's approximate percentile. |
| `oracle-hard` | The same panel with replacements that maximize the number of planted near misses. |
| `padded` | The random oracle panel with neutral filler before and after it to match full-roster length and the length preceding the owner. |

Oracles use the label solely as experimental controls. They apply to returning tasks only. Compare
`oracle-random` with `oracle-hard` for distractor similarity and with `padded` for additional context at
fixed candidate count. Comparing `padded` with `full` keeps roster length fixed while changing the
number of choices. Repeated filler can itself affect the model.

The default unit is a lexical proxy (words and punctuation). For exact counts under a specific local
tokenizer, install `tokenizers` and pass `--tokenizer /path/to/tokenizer.json`. The runner checks both
lengths before a paid run and fails if either cannot be matched. Counts apply to the roster text in
isolation. Provider chat wrapping and tokenization may differ. The manifest records local asset hashes.

## Read a run

- `manifest.json` freezes the plan and source fingerprint. `trials.jsonl` records inputs by ID, exposure,
  prompt fingerprint and individual attempts. Rebuild with `python -m evals.overload report DIR` on the
  same checkout. Reporting requires no key, vectors or tokenizer.
- Offline `hit` is the exact random inclusion probability or the expectation over uniform tie breaks.
  `sample_hit`, position and length describe one seeded draw. Live `hit` is observed visibility.
  Live accuracy requires handing off only to the owner, or to exactly one fresh name for a new topic.
- `curves.svg` and `curves.csv` give scores, paired drops from the smallest N, and **C90**, the last
  tested size before the first score below 90% of the starting score. ≥ means the threshold was never
  crossed. Zero baselines and incomplete runs have no capacity estimate. The CSV also breaks out
  duplicate creation, wrong reuse, missing or extra handoffs, correctness when shown, tokens, selector
  time, routing latency and cost. Diagnostics average completed attempts. The budget includes failures.
- `contrasts.csv` gives the reference minus the alternative at the same N. References are the baseline
  condition, `full` for methods and `oracle-random` for the direct oracle comparisons. A positive
  drop means the alternative scored lower. Scores and changes are fractions.
- Pair by case, seed and repeat. Average within each case before weighting cases equally. The 95%
  intervals for drops resample whole cases 5,000 times and are pointwise. Missing attempts stay in the
  planned counts, and only complete pairs contribute to a change. Treat partial estimates as provisional.
