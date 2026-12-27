# D · Does the summary protect old tasks?

In experiment A the old tasks were never in the chat. D asks about tasks that Poke handled earlier in the same chat and that
OpenPoke has since summarized. The main result is how much less often Poke returns to the right worker with 1,000 workers
listed than with 10, when it sees the chat **exactly as it is** (Native).

## Results

How often the first handoff was right. [The conditions](#the-five-conditions) are explained below.

| Condition | Short, 10 workers | Short, 1,000 | Long, 10 | Long, 30 | Long, 100 | Long, 300 | Long, 1,000 |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Native** | **95%** | **87%** | **84%** | **79%** | **76%** | **71%** | **64%** |
| Matched | 96% | 89% | 83% | 82% | 77% | 69% | 64% |
| Removed | 80% | 53% | 82% | 76% | 72% | 69% | 61% |
| Oracle | 99% | 99% | 100% | 100% | 100% | 99% | 99% |
| Original | not run | not run | 99% | 100% | 96% | 98% | 96% |

- **Poke gets worse in both chats.** Native loses 7.3 points in the short one (95% interval 4.0 to 10.4) and 20.7 in the long one,
  which is one person and has no interval.
- **The summary kept the task, but never a clear link to its worker.** It kept 141 of 150 tasks in the short chat (5 absent, 4
  unclear) and 11 of 45 in the long one (34 absent). In the 4 unclear cases and 2 others, it describes the job in the same
  words as the worker's name, such as "Greenway Electrical fuse box". The reviewers disagreed on whether 4 of those are a link.
- **What that was worth.** With 1,000 workers, Removed is 36 points below Matched in the short chat (interval 28 to 44) and 2
  points in the long one, where little was left to remove.
- **Mistakes**, Native with 1,000 workers. Short, of 450 tries: 23 duplicates, 25 wrong workers, 3 with an extra worker and 6 with
  none. Long, of 135: 44 duplicates and 5 with none.
- **Noise.** In the short chat Matched needed no filler, so it is the same prompt asked again. It came out 1 to 2 points higher.
- **This doesn't test chat length.** Matched adds only 181 to 3,571 tokens to a chat of 32,222. Experiment B covers prompt length.

All the tables are in [example/d-short](example/d-short) and [example/d-long](example/d-long). They use OpenPoke as published. The
[README](README.md#d-does-it-also-happen-when-the-old-task-was-in-the-same-chat) shows the same chats with the short lists.

## The two chats

| | Short (`--chat short`) | Long (`--chat long`) |
|---|---|---|
| People | The 10 test people | 1 development person |
| Chat | The finished A–C chats, exactly as saved | A new chat of all 1,250 tasks |
| Times the summary was rewritten | About 4 | 94 |
| Questions | 15 per person, 150 in all | 45 |
| Conditions | Native, Matched, Removed, Oracle | The same four and Original |
| Lists | 10 and 1,000 workers | 10, 30, 100, 300 and 1,000 |
| First handoffs | 3,600 | 3,375 |

The short chat gives an interval across 10 people. The long chat is a stress test on one person's history.
Within each chat, the comparison holds history fixed as the list grows.

**The short chat** needs no new conversation. It asks about tasks among the last 60 that are now only in the summary. It starts
from two published files per person: `people/` has the chat and the workers, and `history/` has every task. A build records a
fingerprint of both and refuses to load if they change. A–C didn't keep Poke's own replies to those messages, so Original
can't be rebuilt.

**The long chat** is played from an empty start:

1. The planner of A gives 1,250 tasks over 21 months. Each gets a full script, with the worker's reports and the person's replies.
2. For every message, Poke sees only the workers made so far. The first worker it picks sends the scripted report back. If
   nobody was picked there is no report, and the scripted reply is skipped.
3. OpenPoke's own code summarizes the chat after every 100 log entries and keeps the last 10 or more as they are. Haiku 5.5 writes
   the summaries as well, while the original OpenPoke uses Sonnet 4. A summary may be up to 64,000 tokens here, twice as many as in A–C.
4. The chat, the summaries and the workers are frozen. Every question is asked at that same moment, and none enters the chat.

### Unresolved drafts in the long chat

In task `t1247` of the [saved replay](chronology/people/ellen.json), Ellen replied “Yes, that reads well. Send it.”
Poke asked which of several waiting drafts she meant. The script moved on to the next task without answering.
Unresolved drafts accumulated, and Poke rarely handed off approvals in the second half.

| Tasks | Planned draft approvals | Approvals shown to Poke | No handoff after approval | Second worker report |
|---|---:|---:|---:|---:|
| 1–625 | 260 | 258 | 17 | 241 |
| 626–1,250 | 268 | 266 | 255 | 11 |

Two approvals in each half were skipped because the first worker report never arrived. These counts exclude drafts
deliberately left waiting for approval. A second report means a worker received the handoff, regardless of whether
it was the right worker.

Only 6 of 28 candidate tasks with scripted draft approvals qualified for scoring, all from the first half.
The backlog and the exclusion of incomplete exchanges limit what this replay can tell us about ordinary use.
The difference between the short and long chats cannot be attributed to the number of summary rewrites alone.

The drop with a longer list is not limited to questions about drafts. With the normal chat, the 24 about tasks without a draft
fall from 86% with 10 workers to 60% with 1,000, and the 21 about a draft from 83% to 68%. In the 10 short chats, 275 of 277
draft approvals reached a worker.

## Which tasks are asked about

- Tasks are drawn before any answer exists, and **never by what the summary kept**.
- The worker must have handled only that task, and the exchange must be complete and no longer in the recent chat.
- The two checkers must agree on which task the message means, and that it needs a worker to act.
- The long chat asks about 15 drafts still waiting for approval and 30 finished tasks, because OpenPoke tells its summaries to
  drop what is complete. All 150 in the short chat are finished. Real use may have another mix.
- The long chat had 90 candidates: 45 were used, 39 dropped for an incomplete exchange or a shared worker, 5 because the
  checkers didn't agree with the plan, and 1 for a missing question.

## The five conditions

| Condition | What Poke sees |
|---|---|
| Native | The chat as it is. This is the main result. |
| Matched | The same, plus neutral filler, to be as long as the ones below. |
| Removed | Every line of the summary and every recent turn about the task is cut. |
| Oracle | Removed, plus the original request and the name of its worker. |
| Original | Removed, plus the whole original exchange. |

- **Two models mark what to cut**, Sonnet 5.6 and GPT-5.6 Luna Pro. They see the original exchange and the numbered summary, but not
  the question or any answer. Everything that either marks is cut. They also say whether the summary still has the task and
  its worker, and a disagreement counts as unclear. Their verdicts never decide which questions count.
- **Five questions share one chat and one list**, each with a different right worker, and all five tasks are cut or put back
  together. So a rule that ignores the message can get at most one in five right.
- **All conditions but Native are equally long**, within 1%.
- **Each worker takes a turn** in the first, middle and last third of the list. Shorter lists are part of the longer ones.
- **A worker that isn't on the list still exists.** Handing work to one counts as a wrong worker, not a duplicate.

Limits of these edits: a cut can miss a paraphrase or remove something unrelated on the same line, and what is put back stands out
more than it would in a real chat.

## Run a free rehearsal

The short one takes about a minute and the long one about six. Both test only the steps. The stand-in for Poke
recognizes a real task only from the Oracle's note, so in the short chat Oracle scores high and the others about 0%.

```bash
python -m evals.overload make --experiment D --chat short --rehearse --cap 100
python -m evals.overload offline --experiment D --chat short --rehearse
python -m evals.overload run --experiment D --chat short --rehearse --cap 100
python -m evals.overload score --experiment D --chat short --rehearse
```

For the long chat, use `--chat long --people ellen` in all four, and `--cap 1000` in `make` and `run`. For a paid run, replace
`--rehearse` with `--paid` in `make` and `run`, leave it out of the other two, and choose the cap yourself.

- `make` buys the chat and the questions, and `run` the answers. The long chat took about 7 hours, and $11.72 of its $19.10 went
  into playing the chat. Without the provider's cache that part alone would cost about $45.
- Check `spending.jsonl` before resuming. The long replay saves each completed user turn and its report, if any.
  Rerunning the same command resumes from the last saved turn. You may pay again for calls made during an interrupted
  turn or another unfinished job. The short chat reuses the saved A–C conversation.
- Paid files go to `chronology/`, and rehearsals to `rehearsal/chronology/`. Only `people/`, `results/` and the long chat's `cards/` are published.

## The files in a report

| File | What it has |
|---|---|
| `results.csv`, `curves.svg` | Share right by condition and list length |
| `effects.csv` | Paired changes, with intervals from resampling whole people |
| `retention.csv` | What the summary kept |
| `slices.csv` | Results by age, summary rewrites, hint, status and what was kept. Descriptive only |
| `design.csv`, `replay.csv` | One row per question, and one per played chat |
| `baselines.csv` | Simple rules on the same prompts |
| `evidence.jsonl`, `instructions.txt` | For people who want to check what the summary kept. Keep `cuts.jsonl` from them until they are done |
| `status.json` | Says `complete` once the report is whole |

To have people check the questions, use `review` as [in A–C](README.md#run-it), with `--experiment D`, `--chat` and `--size`.
