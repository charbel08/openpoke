# D · What happens to an old task after repeated summarization?

**Primary question.** After Poke has actually handled an old task, how much does its chance of returning to the
same worker change when the visible list grows from 10 to 1,000? The primary estimate is the paired difference
in correct first handoffs (1,000 minus 10) with the **untouched** history. A negative value means degradation.
There are no paid D results in this PR.

A's old tasks were absent from its shared conversation from the start. D generates a new history. Comparing
D with A directly would conflate different tasks, workers and list orders. Use the controls within D.

## One timeline per person

1. Start with the same 1,250-topic, 21-month planner as A. Generate full scripts for **all** topics, including
   worker reports and, where appropriate, user approvals and second reports. Space the starts by at least ten
   minutes. The writer never sees worker names. A missing script stops the build.
2. Start OpenPoke with empty logs and an empty registry. For every turn, show only workers created so far.
   Run the interaction agent through its first dispatch, send a scripted result back from the first dispatched
   worker, and record further handoffs triggered by the report. A turn without a dispatch gets no invented report.
   Skip the scripted approval if no report came back. A report is a prerequisite, though this does not guarantee
   that Poke displayed the draft correctly. Execution is simulated and no mail is sent. Wait for background work
   after each turn.
3. Let OpenPoke's own scheduler, prompt, log and working memory summarize the conversation repeatedly. The default
   threshold is 100 log entries with a tail of 10. This counts entries, not tasks. As in A–C, Haiku 5.5 is used
   for both Poke and the summarizer. The server's default model mix may behave differently.
4. Freeze the final summary, raw tail, registry and probe time. Keep the script, complete episodes, every handoff,
   and every summary with its inclusive cutoff. Verify them again on load. A failed compaction or fewer than
   1,000 distinct nonblank registered workers stops the study. No roster padding or substitution from A.
5. Ask every return separately at the same frozen time, two hours after the last task starts. A probe never
   enters another probe's history. Only the displayed names and the assigned memory condition vary.

## Which returns count?

The planner draws old tasks across the timeline, before any answers. It deliberately supplies pending drafts
because the [summary instructions](../../server/services/conversation/summarization/prompt_builder.py) ask to
drop completed items. Each set of 30 potential returns has ten pending drafts where possible. Around 4% of
other contact tasks outside the candidate pool also wait for approval. The sample is a stress test, with no
claim that the proportions match real usage.

Keep the first **five pending drafts and ten tasks acted on** per person in seeded candidate order. The latter
include approvals, completed requests and reminders. Use up to three candidate sets. The follow-up writer sees
the earlier texts and scripted outcomes. Ask for a fresh inbox check, an email follow-up or a reminder change.
Two independent checkers must identify the intended earlier request from the dated requests, without the
planned answer, and reject direct restatements that need no worker action. Exclude missing questions,
disagreements, named answers,
shared or multiple owners, missing reports and exchanges still in the raw window. The correct worker must have
handled only this topic, including any subsequent report-triggered dispatches. Record every decision in
`build/selection-*.json`. Stop on a shortfall. **Never select by summary retention or scored answers.**

The checkers determine intended ownership with access to the original requests. Some probes can still be
ambiguous from what Poke sees. Clarifications and direct answers both count in `no_worker`. This measures
routing. It cannot judge whether a direct response or clarification was appropriate. Use the blinded check below.

## Matched interventions

Two independent model reviewers (Sonnet and GPT, as for question checking) inspect the original episode, true
owner, numbered summary lines and recent turns. They do not see the probe, displayed list or Poke's scored
answers. They classify the **summary alone** as explicitly linking task and worker (`linked`), retaining the task
without that link (`task`), missing the task (`absent`) or uncertain (`unclear`). An isolated name is insufficient.
Disagreements count as unclear. Every selected task stays in the denominator.

**Five questions share one history and roster.** Form one group of five pending drafts and two groups of five
acted-on tasks, in selection order without looking at retention. Include all five owners at every size. For each
condition, size and draw, independently ask the five questions with byte-identical history and list. Each has a
different correct owner. A deterministic rule ignoring the request, even one that locates the first restored
report or the last oracle note, can get at most one in five right. That bound applies to the complete group,
not individual retention slices. The other four owners are deliberately plausible alternatives. The 10-worker
case therefore has a higher concentration of probed tasks than a random production list.

| Condition | Evidence given to Poke |
|---|---|
| Native | Unchanged final summary and recent turns. Use this for the primary curve. |
| Matched | The same evidence plus neutral padding. This measures any effect of the padding itself. |
| Removed | Remove the union of marked lines and recent turns for all five tasks, including literal owner or request matches. |
| Oracle | Starting from Removed, insert all five original requests and their actual owners at the end of the summary, oldest first. |
| Original | Starting from Removed, restore all five complete timestamped exchanges, oldest first, before the remaining recent turns. |

Count tokens in the rendered histories once per group, using the model's token counter. Pad within the summary
so the four controls are pairwise within 1%. The roster and current message are identical within a comparison.
Vary roster length deliberately. A longer list increases both distractors and tokens, as in A. Use B for a
separate prompt-length diagnostic.

Use 10, 30, 100, 300 and 1,000 listed workers with three seeded draws. The owner appears once per draw, in the
first, middle and final third in turn. All smaller lists are ordered subsequences of the larger ones. Random
ordering breaks the newest-worker shortcut. The private registry always contains **all** replayed workers,
possibly more than 1,000. Dispatch to a hidden existing worker counts as a wrong worker, not a duplicate.
There are 75 first handoffs per return and 1,125 per person. Trial order is shuffled within person.

## Reading the evidence

- `replay.csv` counts topics, reports, skipped approvals, workers and summaries. `design.csv` records the
  intended action, group, age, summary cycles since the full episode crossed a cutoff, review agreement,
  group cuts and measured history lengths. `evidence.jsonl` and `instructions.txt` can go to independent
  retention reviewers. Keep `cuts.jsonl` private until their review is over.
- `baselines.csv` measures the mean number of listed names found in history, the fraction where only the correct
  name overlaps, and how often the first overlapping name, the last listed worker or the most recent report wins.
  Overlap is a case-insensitive substring match. These three rules ignore the request. The final column uses
  BM25 to match the request to the displayed names alone.
- `results.csv` and `curves.svg` show accuracy by condition and size. `effects.csv` pairs question and draw,
  averages draws within question and bootstraps entire people 10,000 times. With one person there is no interval.
  Check that `status.json` says `complete` before using a report. An interrupted rescore can leave an earlier
  table on disk. Only the native endpoint comparison is primary.
- Compare each edit with Matched and both restorations with Removed. In the difference of changes, a positive value means the edited
  curve fell less, or rose more. Compare Matched with Native to check for a padding effect. If no evidence was
  cut, Matched and Removed can be identical prompts. Independent samples may still differ.
- `retention.csv` counts each return once, including uncertain cases, with separate rates by scripted status.
  `slices.csv` describes age, cycles, hint, status and retention. These groups are observational.
- Redaction can miss paraphrases or remove unrelated details on the same line or turn. Restored evidence is
  unusually salient. The oracle tests the benefit of an explicit association. Its gain alone cannot establish
  that the summarizer caused a failure. A task may also have been intentionally retired.

## Run a free rehearsal

Use the [same dependencies](README.md#run-ac) as A–C. D has separate files and requires all three draws.
The two profiles below are development profiles. The stand-in produces numbered requests, generic summaries
with no task evidence, and planted routing errors in the final probes only. Its outputs test the pipeline only.
The stand-in creates enough distinct workers by design. Whether a paid replay reaches 1,000 is an open pilot question.

```bash
python -m evals.overload make --experiment D --rehearse --people ellen dwayne --cap 1000
python -m evals.overload offline --experiment D --rehearse --people ellen dwayne
python -m evals.overload run --experiment D --rehearse --people ellen dwayne --cap 1000
python -m evals.overload score --experiment D --rehearse --people ellen dwayne
```

For a blind ambiguity check, export one native prompt per question, holding the draw fixed within each group
and balancing the three positions across groups. Use separate
reviewers at different sizes to avoid revealing the answer from another roster. Share only `prompts.jsonl`.
Grade `NEW`, `AMBIGUOUS` or one of the exact displayed names using [the review format](README.md#run-ac).
Review never filters the study.

```bash
python -m evals.overload review --experiment D --rehearse --people ellen dwayne --size 1000 --out /tmp/d-review
```

## Estimated provider cost

Expect **about $21.50 for one person or $215 for ten** at the rehearsal's cache reuse rate. Budget
**$25 per person ($250 for ten)** and check the first person's actual spend before scaling.
These are USD estimates. No paid D run has been made.

| Stage | One person | Ten people |
|---|---:|---:|
| Write 1,250 scripted exchanges | $6.01 | $60.10 |
| Replay the timeline and summarize it | $13.00 | $129.96 |
| Write and check the return questions | $0.42 | $4.19 |
| Review retention with two models | $0.80 | $7.97 |
| Run 1,125 new first handoffs per person | $1.23 | $12.33 |
| **Total from scratch, approximately** | **$21.50** | **$215** |

With the history already frozen, only the last row applies to a fresh set of routing calls. Reusing identical
saved answers with `score` is free. The ten-person column projects the two-profile mean, excluding a separate
development pilot. Amounts are rounded independently.

The estimate averages Ellen and Dwayne's stand-in usage at the [benchmark rates](models.py), checked against
[Anthropic](https://platform.claude.com/docs/en/about-claude/pricing) and
[OpenRouter](https://openrouter.ai/openai/gpt-5.6-luna-pro). Count one build including writer retries,
94–95 summary cycles, one set of questions and the trials matching the final manifest. The stand-in bypasses
retention review. For that row, price 15 packets per person to each reviewer, averaging about 8,900 input
tokens and assuming 3,000 output tokens including reasoning per call, without a cache discount.

**Cache sensitivity.** Repricing the same token counts with no reuse (Claude cache hits priced as five-minute
writes and GPT hits as fresh input) gives roughly **$34 per person or $340 for ten**. Actual costs could
exceed this. The fake summary is about 1,300 tokens. Longer summaries, extra question sets and retries
can raise the bill. Haiku's rates increase fivefold on individual prompts over 100,000 input tokens.

## Later provider runs

Only `make` and `run` can contact providers. They require explicit mode and a finite cumulative cap.
Keep `--experiment D` on every command. For a paid study replace `--rehearse` with `--paid` only on those two
commands, choose a fresh budget appropriate to the study, and omit `--rehearse` on the offline commands.
The example cap above is simulated. `--cap` is cumulative across both stages and prior paid runs. For a
pilot with $35 of headroom, add $35 to the existing paid ledger total and use that same cap for both stages.
The runner reserves funds before each call and can stop short of the cap.

D stores builds, checkpoints, frozen people and trials under `evals/overload/chronology/` or
`evals/overload/rehearsal/chronology/`. The cumulative ledger is shared with A–C in the same mode. Rerun
the same command after a stop. Accepted scripts and probe batches are frozen in `build/pins`.
Each completed user/report pair is checkpointed. An interrupted pair may be
bought again. Changing inputs or protocol can invalidate prior work. Preserve the whole study directory and
ledger for reproducibility. Do not publish a rehearsal as evidence about Poke.
