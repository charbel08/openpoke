# Execution agent overload

OpenPoke puts every worker's name in the interaction prompt. This eval measures whether Poke still gives
work to the right worker as that list grows, and whether showing fewer names helps.

- **The problem:** Poke picks the right worker less often as the list grows, even when the right name is on it.
- **The fix that works best so far:** show 10 names, the 3 most recent workers and the 7 best word matches.
  Poke then makes the right choice on 92.2% of messages, up from 85.5%.

## Does the full list hurt routing?

Yes. **Routing continuity drops when a short list that always includes the right worker grows to the full
historical list.** Continuity means that a returning message goes to the worker that already has the task.

Unmodified OpenPoke got the same 94 messages with 10, 50 and all earlier workers listed. Each one returns
to an earlier topic and needs a handoff. Only the list changed. The model was Claude Haiku 5.5, with three
tries per message and size. The lists of 10 and 50 act as a perfect shortlist. They do not show how
OpenPoke behaves early in a chat, when few workers exist.

| Workers listed | Right | Misplaced | Duplicate | Wrong worker | No worker | Right + extra |
|---|---:|---:|---:|---:|---:|---:|
| 10 | 93.3% | 5.0% | 14 | 0 | 4 | 1 |
| 50 | 85.5% | 9.6% | 25 | 2 | 14 | 0 |
| All (53 to 150) | 83.7% | 12.8% | 33 | 3 | 10 | 0 |

The last four columns count tries, out of 282 per size. From 10 workers to all:

- **Right fell by 9.6 points** (95% interval 5.0 to 14.5). The mark set before the run was a drop of at
  least 10 points with an interval clear of zero, so the result narrowly missed it.
- **Misplaced rose by 7.8 points** (3.9 to 12.1). Of the 36 misplaced tries with the full list, 33 were
  duplicates. Poke created a new worker for a task that already had one.
- **Most of the drop came by 50 workers.** The further change from 50 to all was 1.8 points and could be
  chance (interval from a drop of 6.7 to a gain of 2.9).

Two checks on what this means:

- **It holds when only one worker counts as right.** 15 of the 94 messages accept more than one worker.
  On the other 79, right fell from 92.4% to 84.0% (8.4 points, interval 3.2 to 14.2) and misplaced rose
  from 5.5% to 12.2% (6.8 points, 1.9 to 12.0).
- **A duplicate can still have the right context.** With the full list, Poke told the new worker about a
  contact that the right worker had been given in 29 of 33 duplicates. Those tasks may still succeed. The
  cost is a split history and one more name on the list. This eval does not measure whether tasks succeed.

This is one simulated chat, one model and at most 150 workers, so these rates do not estimate production
traffic. The run made 957 tries (980 provider calls) with no errors and cost $4.04.
`python -m evals.score stress` reproduces it from the [saved answers](results/stress.jsonl).
[Choose a replay](#choose-a-replay) explains the setup.

## Does a shorter list fix it?

Yes. Poke got the same 149 messages with three different lists. Both short lists beat the full one.

| Names Poke sees | **Overall** | Returning topic | Quick follow-up | New topic |
|---|---:|---:|---:|---:|
| Every worker (OpenPoke today) | 85.5% | 81.5% | **94.4%** | 93.3% |
| BM25: the 10 best word matches | 90.6% | **90.4%** | 87.0% | 93.3% |
| **Mix: 3 most recent + 7 best word matches** | **92.2%** | **90.4%** | **94.4%** | **96.7%** |
| *Messages* | *149* | *101* | *18* | *30* |

Each score is how often Poke made the right choice. For a returning topic or a follow-up, that means giving
the work to the worker that already has it. For a new topic, it means creating a worker or reusing one that
fits. **Overall** counts every message equally. Bold marks the best score in each column.

BM25 is a standard word search. Here it compares the message with each worker's name and earlier requests.

**What this shows**

- **A shorter list helps.** Against the full list, BM25 gains 5.1 points overall (95% interval 0.9 to 9.6)
  and the mix gains 6.7 (2.9 to 10.7).
- **The mix is ahead of BM25, but not by a clear margin.** The gap is 1.6 points and could be chance
  (interval from a loss of 1.4 to a gain of 4.5).
- **The difference is in the follow-ups.** “Send it” gives BM25 nothing to search for, so the right worker
  was missing from its list in half of the follow-up tries. The gap in scores comes from 3 of 18 messages.
- **With the chat's own proportions, the mix stays first but BM25 drops to last.** In the whole chat, 19%
  of messages return to a topic, 60% follow up on one and 21% start one. Weighted that way, the full list
  gets 91.8%, BM25 89.0% and the mix 94.2%.

**What Poke did with returning topics** (303 tries per list)

| Names Poke sees | Right worker | Duplicate | Wrong worker | No worker | Right + extra |
|---|---:|---:|---:|---:|---:|
| Every worker | 247 | 40 | 5 | 11 | 0 |
| BM25 | 274 | 15 | 6 | 6 | 2 |
| Mix | 274 | 16 | 3 | 7 | 3 |

**How it was run.** Only the list changed. The model was Claude Haiku 5.5. Returning topics and follow-ups
got three tries each, and new topics got one. Seven returning messages are left out because Poke may answer
them without a worker. The run made 1,224 tries with no errors and cost $4.89.

**Limits**

- The mix was chosen after seeing these messages, so its scores may be a little high.
- There are too few follow-ups and new topics to separate the lists on those columns alone.
- Scores move between runs. On the same 94 messages, the full list got 83.7% in the first test and 80.1%
  here. Counting both runs, each short list still gains about 8 points on them.

To reproduce it from the saved answers for [every worker](results/full.jsonl), [BM25](results/bm25.jsonl)
and the [mix](results/mix.jsonl):

```bash
python -m evals.score bm25 --against full
python -m evals.score mix --against full
python -m evals.score mix --against bm25
```

## The original experiment

An earlier experiment on all 108 returns showed a larger rise in misplaced work, from 5.6% with about 10
workers to 18.2% with up to 151 (+12.7 points, 95% interval +8.4 to +17.2). It had three flaws, which the
[controlled test](#does-the-full-list-hurt-routing) fixes:

- Its lists included workers created later in the chat, with backdated logs. All seven wrong-worker picks
  with the longest list went to such workers.
- Its small list kept the names mentioned in the conversation. For 43 of 108 returns, that left the owner
  as the only name absent from the transcript. Excluding those cases, misplaced still rose from 11/195 to
  38/195.
- It hid prior workers from five new topics because they would later handle the topic.

The simulation itself misplaced 10 of these 108 messages with about 102 workers on average.
`python -m evals.score` reproduces the original experiment from 1,062 saved decisions.

## Run offline

From the repo root, install the server requirements and pytest. These commands need no API key.

```bash
python -m pip install -r server/requirements.txt pytest
python -m evals.baselines
python -m evals.shown
python -m evals.shown --method mix --top-k 10
python -m evals.shown --sizes stress10 stress50 stressall
python -m evals.score stress
python -m evals.score mix --against full
python -m evals.score
python -m pytest tests
```

## Can a shorter list keep the right worker?

A hit means **at least one** labeled owner is in the first k names. Each message contributes once.
These results only show whether the right name is on the list.
[Does a shorter list fix it?](#does-a-shorter-list-fix-it) shows what Poke then chooses.

| Returning messages | Ranking | @1 | @5 | @10 | @20 |
|---|---|---:|---:|---:|---:|
| 108 visit openers | Most recent request | 0.0% | 1.9% | 3.7% | 14.8% |
| | BM25 on names | 65.8% | 77.6% | 81.2% | 83.2% |
| | BM25 on names and earlier requests | 87.0% | 99.1% | 100.0% | 100.0% |
| | Mix: 3 most recent, then BM25 | 0.0% | 94.4% | 99.1% | 100.0% |
| 18 immediate follow-ups | Most recent request | 96.3% | 100.0% | 100.0% | 100.0% |
| | BM25 on names | 1.7% | 9.9% | 22.4% | 35.1% |
| | BM25 on names and earlier requests | 11.1% | 44.4% | 50.1% | 67.2% |
| | Mix: 3 most recent, then BM25 | 96.3% | 100.0% | 100.0% | 100.0% |
| 8 returns, second user (`holdout`) | Most recent request | 12.5% | 12.5% | 25.0% | 62.5% |
| | BM25 on names | 21.0% | 48.7% | 59.8% | 82.1% |
| | BM25 on names and earlier requests | 37.5% | 87.5% | 87.5% | 100.0% |
| | Mix: 3 most recent, then BM25 | 12.5% | 87.5% | 100.0% | 100.0% |

Neither signal works alone. BM25 on names and earlier requests keeps an owner in the top 10 for every
visit opener, but for only half of the follow-ups and 7 of the 8 returns from the second user. Recency
does the opposite.

**The mix covers all three groups.** A list of 10 holds the 3 most recently asked workers and the 7 best
matches among the rest. It keeps an owner for 107 of 108 openers and every message in the other groups.
The miss, “Is Leo's dentist thing still next Wednesday?”, can be answered without a worker. Compare the
mix at 10 or more, because its first three places always go to the most recent workers.

The mix was chosen after seeing these messages, including the second user's, so its scores are
optimistic. The exact split matters little. Keeping anywhere from 1 to 5 recent workers finds 107 or 108
openers, 17 or 18 follow-ups and all 8 returns from the second user.

The shortest gap since a labeled owner's last request was over 29 hours for the 108 openers.
The follow-ups come seconds after an earlier handoff and include messages like “Send it”.
The two groups exercise different kinds of memory, so an average alone can hide a weakness in one.
With 8 questions, one answer moves the second user's score by 12.5 points.

- `recency` sorts by the latest **agent request**. Background actions and tool results do not reset it.
- `names` uses one worker name per document. `bm25` adds all of that worker's earlier handoff
  instructions. The query is only the latest user text. Both use lowercase alphanumeric terms,
  distinct query terms, BM25 with k1 = 1.2 and b = 0.75, and corpus statistics from that turn.
- `mix` puts the 3 workers with the latest agent requests first, then ranks the rest as `bm25` does.
- `evals.baselines` averages over uniform tie breaks, including zero scores. It also reports the
  101 required handoffs separately. `evals.shown` checks real prompt rendering for all returns.
  It samples three seeded tie breaks for ranked lists, so the two outputs can differ slightly.
- `server` uses the current server renderer. Ranking changes only the prompt during the eval.
  The dispatch tool can still reuse a worker by exact name even if it was hidden.

## Choose a replay

Use the same `--sizes` values for `evals.shown` and `evals.run`. Most of them name a kind of replay, not
a number of workers.

| Condition | Cases | What changes |
|---|---:|---|
| `chronological` | 108 returning, 30 new | Only workers and log entries strictly before the turn. No topic or answer filtering. |
| `followups` | 18 returning | Same cutoff, with six approvals, six corrections and six contextual requests. |
| `stress10 stress50 stressall` | 100 returning, 19 new per size | Only visits with at least 50 prior workers. Compare 10, 50 and every prior name for the same messages. |
| `holdout` | 8 returning, 4 new | Separate synthetic user with 28 workers, including similar names and shared contacts. |
| `10 50 all` | 108 returning, 30 new per size | Reproduce the original experiment. |

Every try resets the logs and roster, uses the saved transcript and freezes OpenPoke's user clock at
the message time in America/New_York. The next turn starts from its own saved state. This avoids
cascading errors and cannot measure the effects of accumulating duplicates over time.

**Controlled stress.** The smaller views include all accepted owners and permitted reuse options.
Remaining names are sampled without favoring workers mentioned in history. The subsets are nested,
seeded by message and attempt, and shown in creation order. Each 10-name view has multiple
unmentioned distractors. The full historical roster remains on disk for dispatch and scoring.
Use the default `server` method to isolate list size. Ranking a preselected stress subset also
changes ordering and can remove an owner. Use chronological replay to evaluate retrieval.

**Separate snapshot.** Run `python -m evals.baselines --holdout` or use `--sizes holdout` for rendering
or routing. The four rankings above have now been scored on it, so a method tuned from here needs new
questions for its final check. The 12 questions are alternative turns from one authored snapshot, each
starting from the same state. This small public fixture is a check for overfitting. A second long chat
would give stronger evidence of generalization.

## Compare model decisions

Only `evals.run` calls OpenRouter. It needs `OPENROUTER_API_KEY` and runs OpenPoke's own interaction
loop until the first batch of handoffs. Workers are stubbed, so no downstream tasks run.
Each returning message gets three tries and each new topic gets one. Use a separate run name per method.

Set `CAP` to a total budget in dollars **per results file** and `BOUND` to a conservative upper bound
in dollars for a single call including input and output. Check your chosen provider's pricing first.
With Claude Haiku 5.5, `0.02` leaves room. The dearest of the 1,096 calls in the original experiment
cost $0.0056. One method costs about $1.65 for `chronological` and `followups`. The three stress sizes
cost $4.04.

```bash
python -m evals.run full-rerun --sizes chronological followups --cap "$CAP" --max-call-cost "$BOUND"
python -m evals.run recent-rerun --sizes chronological followups --method recency --top-k 10 --cap "$CAP" --max-call-cost "$BOUND"
python -m evals.run bm25-rerun --sizes chronological followups --method bm25 --top-k 10 --cap "$CAP" --max-call-cost "$BOUND"
python -m evals.run mix-rerun --sizes chronological followups --method mix --top-k 10 --cap "$CAP" --max-call-cost "$BOUND"
python -m evals.score recent-rerun --against full-rerun
python -m evals.score bm25-rerun --against full-rerun
python -m evals.score mix-rerun --against full-rerun
python -m evals.run stress-rerun --sizes stress10 stress50 stressall --cap "$CAP" --max-call-cost "$BOUND"
```

The runner reserves the bound before each request. A failed call loses only that try. If its charge is
unknown, such as after a timeout, it counts as the full bound, so **the budget depends on that bound**.
Run the same command again to retry failed tries or to continue with a higher cap. Finished answers are
never paid for twice. A call that costs more than the bound stops new work until you raise the bound.

Continuing needs the same code, data, model and replay settings. A run that was killed leaves a `.pending`
file. Check its charges before clearing that marker.

Results stay in `evals/results/<name>.jsonl`. Commit them so that others can score them for free. They
stay readable until something Poke was given changes. New labels simply mark the same answers again.

### Interpreting the scores

- **Required returns.** Right means every selected name belongs to the accepted owners. Duplicate
  means only new names were chosen. Wrong means an unrelated existing worker was chosen without an
  owner. Misplaced combines duplicate and wrong. A correct owner plus an unrelated worker is extra.
  Report no handoff separately. Lower misplaced can hide a drop in delegation.
- **Direct answers.** Seven returning questions allow a direct reply or clarification. They are
  reported separately and the reply remains ungraded. The policy and evidence appear in
  [annotations.json](data/annotations.json).
- **New topics.** One new worker is the default. Nine cases also permit specific prior workers.
  A handoff exclusively to unrelated existing workers counts as false reuse. Mixed handoffs that
  include a valid choice are extra.
- **Paired changes.** Compare only matching replay, message and attempt with the same model.
  The report averages paired differences within message and resamples whole topics 10,000 times
  for a 95% interval. Treat incomplete comparisons as provisional. Failed calls are excluded.
- **Overall.** The share of right choices across returning topics, follow-ups and new topics. Every
  message has equal weight. An allowed reuse counts as right. Direct answers are left out.
- **Overhead.** Each run records the displayed names, roster characters and lexical tokens
  (words and individual punctuation marks). These are offline size proxies. Provider prompt tokens
  cover the entire prompt across calls when available. The report includes known cost and p95
  latency from ranking through the routing decision, excluding fixture setup and worker execution.

## Provenance and limits

[Messages](data/messages.json), [workers](data/workers.json), [transcripts and logs](data/saved_chat.tar.xz)
and [original decisions](data/baseline.json) come from one simulated five-month chat and its replays.
OpenPoke at `5b5f635` used Claude Haiku 5.5 for all roles, with a fake inbox. The chat contains 735
messages across 156 planned topics. Claude wrote visit openers in advance. A simulated user, Robin,
wrote follow-ups during the chat. OpenPoke created and named 151 workers. Prior handoffs identify
accepted owners, with 16 multi-topic worker assignments matched manually.

[Follow-ups](data/followups.json) reference a later transcript that extends an earlier snapshot
verbatim. The loader cuts it immediately before the user turn and rejects changed summaries.
These examples and policy exceptions were curated after inspecting the chat. [Mara's snapshot](data/holdout.json)
is separately authored. All scores concern continuity of routing. A new worker may still complete
a task correctly, and reusing the right worker does not guarantee a correct result.
