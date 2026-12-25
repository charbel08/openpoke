# When does a longer roster break routing?

The outcome is **the first handoff to the existing owner** of a returning task. OpenPoke can dispatch
to anyone in the registry, including workers omitted from the prompt. Worker execution is stubbed.
Creating a duplicate splits the history even if the new worker could finish the job.

**What we know today.** [PR #1](https://github.com/charbel08/openpoke/pull/1) recorded a 9.6 percentage
point drop in correct handoffs when an owner-guaranteed ten-name list expanded to the historical roster.
This branch reproduces that result from the saved decisions and checks four synthetic experiments
offline. **There are no synthetic model scores yet.** The calibration below finds substantial differences
between the two workloads. Treat the generated cases as controlled stress tests.

## Reproduce without a model

Run from the repository root with the server dependencies installed. The checkout of PR #1 is optional
except for historical calibration. No command below makes a provider call.

```bash
python -m pip install -r server/requirements.txt pytest
python -m evals.overload offline --experiment A --out evals/results/overload/A
python -m evals.overload offline --experiment B --out evals/results/overload/B
python -m evals.overload offline --experiment C --out evals/results/overload/C
python -m evals.overload offline --experiment D --out evals/results/overload/D
python -m pytest -q tests
```

Each preset writes a manifest, trial metadata with input fingerprints, and `design.csv` containing
exposure and length checks. The correct worker's presence is controlled by construction.
Use `python -m evals.overload report DIR` to regenerate a run's tables on the same checkout.

## Four matched experiments

The reference uses the same implicit request, short conversation, prior instruction, owner, and two
authored near misses at every size. A near miss is a plausible alternative with a distinct assignment.
Each of the 12 returning development cases gets three roster seeds in the offline presets. Only returning
cases enter these contrasts. The separate new-topic checks are available in custom runs.

| Preset | What varies in a matched trial | Planned comparison of first handoffs |
|---|---|---|
| **A · Size** | Grow from 10 to 25, 50, 100, 250, 500 and 1,000 workers. Only insert background workers. Preserve earlier order and the owner's approximate percentile. | Primary drop from 10 to 100, close to the historical mean of 107. Other sizes trace the curve. |
| **B · Interference** | At 100 workers, replace fixed slots with 0, 2, 5 or 9 near misses. Keep the owner, other names, slots, timestamp of every slot and total lexical length fixed. | Compare zero with each higher count. This measures competition from the authored alternatives. |
| **C · Length** | Use one registry of 1,000. Show the nested ten alone, those same ten with either of two fillers, or all 1,000. Both near misses stay. | Short minus padded measures sensitivity to filler. Padded minus full measures the change from replacing filler with choices. Report both fillers separately. |
| **D · History** | At 100 workers, display ten. Independently vary whether the existing handoff in the transcript names the owner and whether the owner is shown. Hiding swaps just its slot for a neutral name. | Estimate the benefit of naming the owner when hidden, the benefit when shown, and the difference between those benefits across the same four trials. |

**A and B.** A seeded continuous draw replaces the old five possible positions. Rounding can move the
owner by a slot to preserve nesting. Exact percentiles remain available for separate position tests.
Background workers include unrelated groups with shared contacts and subjects. This reduces clues
from repeating words. The number of *planted* competitors is controlled. Incidental overlaps are possible.

**C.** Each removed line is replaced in place with neutral words or short prose. No extra worker tags
are added. At 1,000 names the two padded and full panels each have 11,000 lexical units. The bare ten
have 110. For a specific local tokenizer, install `tokenizers` and add `--tokenizer /path/to/tokenizer.json`.
Padding must match total length and the prefix before **each** retained worker. A mismatch aborts the run.
The default units are words and punctuation. Provider chat wrapping may change token counts.
Repeated filler is itself a treatment. Check whether the conclusion agrees across the two variants.

**D.** Both histories contain a success message. The source label is the exact worker name or
“Name not recorded”. The same context-dependent follow-up is used throughout. The masked, hidden
cell may be genuinely unanswerable. The primary question is how much the visible name helps.
A hidden owner remains reachable by exact name.

See the [684-panel design audit](example/calibration/design.csv) and [paired estimators](protocol.py).
A seed or model repeat adds no new independent scenario.

## Calibrate with PR #1

Use a local checkout or source archive of [revision 62c98c8](https://github.com/charbel08/openpoke/tree/62c98c8439515a6edbe20e0474bbaab3a910d501).
If the PR branch is available on your remote, the following creates a separate detached worktree.

```bash
git fetch origin overload-eval
git worktree add --detach ../pr1-history 62c98c8439515a6edbe20e0474bbaab3a910d501
python -m evals.overload validate --pr1 ../pr1-history --out evals/results/overload/calibration
OPENPOKE_PR1=../pr1-history python -m pytest -q tests
```

The [reader](history.py) verifies the archived files by SHA-256, reconstructs pre-turn transcripts and
requests, excludes direct-answer exceptions and checks saved rosters and trial keys. It reads data
only. The output contains aggregate tables, with no archived messages or model responses.

### Historical model decisions

- On 94 required returns across 66 topics, the historical model chose an accepted owner on 263, 241
  and 236 of 282 attempts at 10, 50 and all 53–150 workers, respectively. The paired drop from 10 to
  all is 9.6 points (95% topic bootstrap interval 5.0–14.5). The smaller views guaranteed the owner.
  Duplicate creation rose from 14 to 33 attempts. The drop narrowly missed PR #1's 10-point criterion.
- The synthetic tasks have one accepted owner. On the 79 historical returns matching this restriction,
  correct handoffs fell from 92.4% to 84.0% (8.4 points, interval 3.2–14.2). Both estimates come
  from a single simulated chat and a single model.
  [Saved routing summary](example/calibration/historical_routing.csv)
- All 18 immediate follow-ups name the owner in conversation. BM25 hid it in 27 of 54 attempts.
  Poke still found it in 20 of those 27. That observation motivates D. Only the future four-cell
  comparison can isolate the effect of the name in history.
  [Saved follow-up decisions](example/calibration/historical_followups.csv)

### Are generated distractors comparable?

For each of the 94 requests and three saved small lists, keep the original query, transcript, size,
owner positions and complete request histories of those ten workers. Replace only the other entries
at their existing positions with synthetic names and instructions. Each replacement has one request
at its predecessor's most recent timestamp. Recompute retrieval from scratch for the 282 matched
hybrids. Their routing decisions are unknown.

| Offline retrieval cohort | Mean workers | Median history characters | Query shares a word with owner title | BM25 @10 | BM25 with history @10 |
|---|---:|---:|---:|---:|---:|
| Historical returns | 107.2 | 76,173 | 78.7% | 100.0% | 48.9% |
| Same turns with generated distractors | 107.2 | 76,173 | 78.7% | 98.9% | 100.0% |
| Synthetic implicit requests | 100 | 149 | 8.3% | 58.3% | 100.0% |
| Same synthetic inputs with explicit wording | 100 | 149 | 100.0% | 100.0% | 100.0% |

**Calibration is partial.** Query-only BM25 changes little when replacing historical distractors
(−1.1 points, paired 95% interval −3.3 to 0.0). Adding the last 256 history terms changes the
picture considerably. The retained ten have rich histories while most generated workers have one
instruction and never appeared in that conversation. The hybrid comparison tests the combined
change in names and histories. Short synthetic summaries and ambiguous wording also make raw
cross-cohort comparisons unreliable. Do not interpret a gap between these rows as a size effect.

[All profiles](example/calibration/profiles.csv) · [Matched changes and topic intervals](example/calibration/bridge.csv)

**Shortcut checks.** At 1,000 workers a query-blind rule previously found the owner in five fixed
positions on all 36 dev panels. Choosing the rarest two-word title suffix among those positions
scored 89.8% expected top-1. The revised generator puts one owner in those slots across 36 panels
and the same rule scores 0.6%. The profiles also check suffix rarity across the full list and picking
titles with frequent words. These probes flag shortcuts. Whether a model used them is unknown.

## Retrieval baselines

```bash
python -m evals.overload offline --conditions reference low high --out evals/results/overload/retrieval
```

The free sweep measures the probability of showing the owner. It averages uniform cutoff ties and
uses K/N for random selection when K ≤ N. The saved [curves](example/curves.csv) and
[contrasts](example/contrasts.csv) cover 6,048 trials at eight sizes from 5 through 1,000. Every
worker fits when N ≤ K. At 1,000, BM25 @10 is 50.0% on reference requests. Adding history gives 83.3%.

![Expected owner inclusion by roster size and interference](example/curves.svg)

For custom runs omit `--experiment`. Select `--sizes`, `--conditions`, `--methods`, `--top-k`, `--cases`
and `--seeds` as needed. Include `reference` and `full` for paired comparisons.

- `full`, `random`, `recency`, `names` (BM25 on titles), `bm25` (titles and prior instructions),
  `mix` (PR #1's three latest agents then BM25) and `bm25-context` (append up to 256 pre-turn terms
  after stripping tags). Only the last uses conversation history for ranking.
- `embedding` requires `--vectors FILE`, a local JSON map from exact queries and titles to nonzero
  vectors of equal dimension. The runner uses cosine similarity.
- `oracle-only`, `oracle-random` and `oracle-hard` use the label to show the owner alone, with
  sampled alternatives, or with as many planted near misses as fit. The nested `short`, `hidden`,
  `padded` and `padded-prose` panels also use known identities. These are experimental controls.
- Other conditions include `pos0`, `pos25`, `pos50`, `pos75`, `pos100`, `shuffle`, `explicit`,
  `paraphrase`, `contextual`, `generic`, `misleading`, `recent` and `long`. Some combinations leave
  inputs identical. Check `same_inputs` before interpreting changes. Only recency-aware selectors see time.

## Freeze and review cases before a confirmatory study

The public [scenarios](scenarios.json) have 12 returns and three new topics on dev, four returns and
one new topic on test. These are small pilot fixtures. Templates, shared contacts and misleading
titles can make cases ambiguous. Neither independent human agreement nor model generalization
has been established.

```bash
python -m evals.overload review --out evals/results/overload/review
```

Give the two halves of `review.jsonl` to separate reviewer groups. Each sees one ten-worker version
of each case. Ask independent reviewers to select an exact name, NEW or AMBIGUOUS before inspecting
`key.jsonl`. Resolve disagreements and freeze the grading set before running any model. Report
ambiguous cases separately. Review covers reference and high interference. D needs separate review.

Use `--pack FILE` instead of `--split` for an independent private cohort. Supply a JSON array with
the same fields as the shipped scenarios and `split` set to `private`. The [loader](pack.py) checks
IDs, duplicate tasks, three-word titles, distinct wordings and nine alternatives. Re-supply the same
file to `report`. Its hash is pinned. Keep private cases, trial logs and answer keys local.
Use one independent topic per case. Select the sample size from pilot variance and a meaningful
minimum effect. Hundreds of seeds on these twelve topics cannot substitute for fresh cases.

## Preview a future model run

Only `live` without `--dry-run` makes provider calls. This preview prints the plan without spending.

```bash
python -m evals.overload live --experiment A --model "$MODEL" --out evals/results/overload/model-A \
  --seeds 0 1 2 --repeats 2 --cap "$CAP" --max-call-cost "$BOUND" --dry-run
```

Set an OpenRouter model ID and dollar limits for a preview. Running without the preview flag also
requires `OPENROUTER_API_KEY`. A bound must cover the largest input and output for one call.
The [runner](runner.py) reserves the bound before each call, counts unknown charges at that bound
and stops scheduling if a call exceeds it. The cap depends on a conservative bound. Resume with
the same command or raise the cap. Inspect charges before clearing a stale `.pending` marker.

The model runner uses the server's interaction loop, a temporary registry of all N workers and
stubbed execution. It checks rendered names before grading. A correct return uses only the owner.
A correct new task uses exactly one fresh name. Report these strata separately. Every live preset
writes `effects.csv` with paired changes. Match case, seed and repeat across every arm, average
within case and bootstrap whole cases 5,000 times. Intervals are pointwise. Missing attempts
stay in expected counts. Interpret incomplete estimates as provisional.

`curves.csv` includes duplicate creation, wrong reuse, missing or extra handoffs, correctness when
shown, tokens, selector time, latency and cost. C90 is the last tested size before the first score
below 90% of the initial score. ≥ means the threshold was never crossed. Single-size, incomplete
or zero-baseline curves have no capacity estimate. `contrasts.csv` subtracts each alternative from
its reference at the same size. All changes in CSVs are fractions.
