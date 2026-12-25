# Does a longer worker list hurt the first handoff?

**Primary outcome** — On a returning task, how often does Poke hand off to the existing owner when
it sees 1,000 workers compared with ten? A negative change means worse routing. The owner appears
in both views. All 1,000 workers remain registered and reachable throughout.

**No new model results.** The historical scores below come from [PR #1](https://github.com/charbel08/openpoke/pull/1).
The new 20-person benchmark has run with a stand-in that deliberately makes mistakes. Its accuracy
only checks that the harness can recover a planted decline. Production routing is unchanged.

## Run offline

Run from the repository root with Python 3.10+ on macOS or Linux. The commands here use no provider keys.

```bash
python -m pip install -r server/requirements.txt pytest
python -m pytest -q tests
python -m evals.overload make --rehearse --people test --cap 100
python -m evals.overload offline --rehearse --people test --out evals/overload/reports/checks
python -m evals.overload run --rehearse --people test --cap 100
python -m evals.overload score --rehearse --people test
```

Use `--people ellen` for a quick trial, `development` for five people or `test` for twenty.
In rehearsal, every amount including the cap is simulated. The stand-in writes numbered messages,
assigns numbered workers, and injects more errors at larger sizes. Its word matches are artificially easy.

The [full rehearsal](example/rehearsal/design.csv) covered 600 questions and 16,128 attempts across the four
experiments. [Exclusions](example/rehearsal/exclusions.csv) show where a contrast was ineligible.
[Curves](example/rehearsal/curves.svg), [decisions by group](example/rehearsal/results.csv) and
[paired changes](example/rehearsal/effects.csv) are test fixtures with planted errors.

## Four matched experiments

Add `--experiment A`, `B`, `C` or `D` to both `run` and `score` to isolate one experiment.
The default runs all four and shares the short and full panels between A and C.
The [panel builder](panels.py) varies the displayed names separately from the [dispatch registry](poke.py).

| Experiment | Change within the same question and attempt | Estimate |
|---|---|---|
| A · Size | Grow a chronological view from 10 to 30, 100, 300 and 1,000 workers by inserting names. Keep each smaller list in order. | Primary change from 10 to 1,000 on the 300 older returns. Also compare 10 to 100 and 100 to 1,000. |
| B · Similar topics | At 100 names, replace exactly five distractors in fixed slots with five distinct similar workers. Keep the owner's slot and the other 94 names on returns. | Five similar workers minus zero. Only questions with both panels enter. |
| C · Prompt length | Show the ten names alone, in place amid neutral filler or short prose, or show all 1,000. Both fillers preserve the original order and length before every retained name. | Each padded view minus short, then full minus each padded view. |
| D · History and visibility | On follow-ups, cross an explicit or masked owner name in history with an owner shown or hidden among ten names. Hide by replacing just that slot with an unrelated worker. | Effect of naming the owner when hidden, when shown, and the difference between the two effects. |

A measures the total effect of displaying more real choices, including position and incidental similarity.
B uses the [plan's similarity rule](plan.py) over all topics, including shared contacts, names, objects and
job types. A score of at least two qualifies. The control removes every qualifying worker. This rule is a
proxy for semantic similarity. Variable title lengths may change the input length in B.

C matches words and punctuation by default. For local token counts, install `tokenizers` and supply
`--tokenizer /path/to/tokenizer.json` to `offline`, `run` and `score`. [Padding](padding.py) aborts if it
cannot match the rendered roster length and each retained prefix. Provider chat formatting may add tokens.
D requires a name in the transcript and none in the current request. Masking removes literal mentions,
including escaped forms. Other clues can remain. The hidden, masked cell may be unanswerable.

### What the score means

The [runtime](poke.py) stubs execution and stops after the first batch containing a handoff.
On an old task or recent follow-up, only the owner may receive it. A fresh name on an old task
creates a duplicate. A new topic requires exactly one genuinely new worker. Reusing a hidden worker
counts as reuse. Extra names, wrong workers and missing handoffs are recorded. This measures continuity
at the first handoff. The eventual outcome of the work is unknown.

- The 15 older returns, ten new topics and five recent follow-ups per person have separate tables and
  intervals. New tasks cannot drive the primary estimate.
- Each attempt redraws a nested list with a deterministic seed. The default is three attempts.
  Pair on person, question and attempt across all cells. Average paired changes within each question,
  then give each question equal weight. The intervals are pointwise 95% percentiles from 10,000 draws
  of whole people. One person gets no interval. CSV scores and changes are fractions.
- The report pins model, code, cohort, selected arms, tries, tokenizer and per-trial input fingerprints.
  An incomplete plan produces no estimate. Keep the same settings to resume or rescore. An explicit
  subset such as `--arms 10 --tries 1` reads only its exact matching rows. Use a new `--out` for a different plan.

### Cheap checks before interpreting a curve

[Offline baselines](example/rehearsal/baselines.csv) report always-new, last-visible and random choices
at each size. For existing owners, the table includes top-one and top-ten inclusion for recency, title
BM25, BM25 over titles and earlier requests, the three most recent plus BM25, and BM25 with the last
256 conversation terms. Ties at the cutoff are averaged. These are retrieval diagnostics. Poke sees
names and conversation, while some rankers also use earlier instructions.

The [fixed-handoff check](example/rehearsal/fixed.csv) uses one existing worker for every question from
the same person, even when hidden. It uses the last worker mentioned in a success report, falling back
to the last registered worker. Any change in grade fails the audit. The measured difference was zero.
Choosing the last *visible* worker is a different rule. It went from 96.7% to 33.0% on rehearsal
follow-ups as the list grew. Check that positional shortcut before interpreting follow-up results.

## Check against saved history

Use a separate checkout of [PR #1 at 62c98c8](https://github.com/charbel08/openpoke/tree/62c98c8439515a6edbe20e0474bbaab3a910d501).
The [reader](history.py) pins nine inputs by hash, reconstructs pre-turn history and verifies historical lists
and trial keys. It reads the archive in memory. Only aggregate outputs are published.

```bash
git fetch origin overload-eval
git worktree add --detach ../pr1-history 62c98c8439515a6edbe20e0474bbaab3a910d501
python -m evals.overload validate --pr1 ../pr1-history --out evals/overload/reports/historical
OPENPOKE_PR1=../pr1-history python -m pytest -q tests
```

**Saved model decisions.** On 94 returns requiring a handoff across 66 topics, correct first handoffs
fell from 263/282 (93.3%) with ten workers to 236/282 (83.7%) with all 53–150 earlier workers.
The drop was 9.6 points (95% topic interval 5.0–14.5), just below PR #1's 10-point criterion.
On the 79 single-owner returns it was 8.4 points (3.2–14.2). In 20 of 27 immediate follow-up
attempts where BM25 hid the owner, Poke found it anyway. Its name was present in history.
[Saved routing](example/historical/routing.csv) · [Follow-ups](example/historical/followups.csv)

**Two offline comparisons.** The [calibration](recorded.py) uses distractors built from the five development
plans with one planned job each. The draw is independent of the current message and answer.

1. [Matched replacements](example/historical/bridge.csv) retain the recorded ten workers, their full histories,
   positions, the original roster size and each replaced worker's latest request time. Across 282 pairs,
   query-only BM25 top-ten inclusion stayed at 100%. Adding history moved it from 48.9% to 100%.
   The replacement workers have thin records and no participation in the original chat. This makes the
   generated workload much easier for that method.
2. [Nested growth](example/historical/retrieval.csv) keeps all earlier workers and adds planned ones to reach
   250, 500 and 1,000. At 1,000, BM25 top-ten inclusion was 95.7% for older returns and 44.5% for
   follow-ups. These estimates cover one recorded simulated chat. They say nothing about what a model
   would choose from the expanded lists.

## Build and review the questions

[Planning](plan.py) fixes every job, date and intended owner before writing. Each person has 1,250 topics
over about 21 months. Poke names most workers without a list. The last 60 topics are played as a chat
with simulated worker reports. The [builder](make.py) asks for spare questions and excludes ambiguous
ownership. It requires exactly 1,000 distinct registered workers and the complete question quotas,
including five named and five unnamed new requests. See `build/selection-*.json` for attrition by wording
and task type, checks and rejected IDs.

Two checkers see the earlier texts and the ending of the authored chat. Each gets opaque question IDs
and must return exactly one decision per ID per batch. Both must independently match the plan.
A single checker cannot supply both votes. This establishes provenance, while Poke has less information.

**Blind review tests whether the owner is identifiable from Poke's view.** Export the actual ten-name
user page of attempt one. Give separate reviewers only `prompts.jsonl`. Ask for one line per prompt,
such as `{"id":"<prompt ID>","answer":"<exact worker name>"}`. Allow `NEW` or `AMBIGUOUS`. Keep
`key.jsonl` and the adjudication sheet `build/review.md` separate until decisions are in.

```bash
python -m evals.overload review --rehearse --people test --out evals/overload/reports/blind
python -m evals.overload review --rehearse --people test --out evals/overload/reports/blind \
  --answers reviewer-1.jsonl reviewer-2.jsonl
```

Use rehearsal files to test the review procedure only. For a frozen provider-written dataset, omit
`--rehearse` on both review commands. `agreement.csv` reports unanimous correctness, ambiguity and
disagreement by task type. Review does not filter the benchmark or certify every panel. Freeze
interpretation rules before seeing model outcomes. Independent review of real questions remains open.

## Provider runs

Only `make` or `run` with explicit `--paid` can contact providers. Check the model IDs and rates in
[models.py](models.py) first. The budget is cumulative across the ledger. Each call reserves an estimate
before dispatch. Unknown charges retain their reservation. An overrun stops scheduling, but provider
billing can exceed estimates. A partial chat is never automatically bought again after a budget refusal.
Inspect the ledger before resuming, since restarting an incomplete chat can repeat earlier calls.
