# Does Poke get worse as its list of workers grows?

OpenPoke keeps workers around so Poke can return to them later. By default, Poke sees every worker's name when deciding
where to send a message. This benchmark measures how often it picks the right worker as the pool grows from 10 to 1,000,
and whether a shorter list helps. It tests Claude Haiku 5.5 on made-up people.

**The biggest drop is on old tasks.** When the list grows from 10 to 1,000 names, Poke picks the right worker 44% of the
time, down from 78%. With the fix, it gets **85%** right at 1,000 workers. The best [combination](#every-combination) we
tried gets **94%**.

## Words used below

| The message is | What that means | Right answer |
|---|---|---|
| **An old task** | About something a worker did a while ago, no longer in the recent chat | That same worker |
| **A new task** | Something nobody has worked on yet | One new worker |
| **A follow-up** | About something still in the recent chat | The worker already on it |

| The list | What Poke sees |
|---|---|
| **Every name** | The name of every worker in the pool. This is the default display. |
| **LRU** | Up to 10 workers, most recently used first. This is a simple baseline. |
| **LRU+BM25** | Those workers plus up to 10 matches by name and past requests, counting each worker once. **This is the fix.** |
| **Fix + check** | The fix with up to 5 suggestions before creating a worker. These are the [archived results](#check-before-creating-a-worker-experimental) from commit `4558255`. |

LRU shows at most 10 cards and the fix at most 20. Each card gives the worker's name and last use, plus previews of its
first request and latest result when available.

## Results

The tables show how often Poke gave the message to the right worker and nobody else. Higher is better. “Workers” counts
the pool before shortlisting. The full registry stays fixed, and Poke can still reach a hidden worker by exact name.

### A. Does Poke get worse as workers pile up?

**Yes, and the fix prevents most of it.** Old tasks, 10 people:

| Workers | Every name (today) | LRU | LRU+BM25 (the fix) | Fix + check |
|---:|---:|---:|---:|---:|
| 10 | 78% | 95% | **94%** | 96% |
| 30 | 69% | 26% | **94%** | 94% |
| 100 | 61% | 5% | **93%** | 93% |
| 300 | 51% | 0% | **88%** | 90% |
| 1,000 | 44% | 0% | **85%** | 87% |

From 10 to 1,000 workers, new tasks slip from 99.3% to 97.3% with every name and from 99.3% to 95.7% with the fix.
Follow-ups score at least 94% with each of these lists at every size. Across all three kinds of message, the average at
1,000 workers is 71% today, 49% with LRU and **90%** with the fix. Adding the check makes it 91%, but messages then cost 38%
more on average, so [we leave it off](#check-before-creating-a-worker-experimental).

### B. Is it only because the prompt gets longer?

**Filler reproduces about half the drop.** Here Poke sees 10 names plus filler, so its
prompt is as long as with 1,000 names (within 1%). These scores cover old tasks for 10 people.

| What Poke sees | Right worker |
|---|---:|
| 10 names | 78% |
| 10 names and filler (one word, repeated) | 61% |
| 10 names and filler (short sentences) | 59% |
| 1,000 names | 44% |

The short lists aren't tested here, because B is about why the full list causes trouble.

### C. Does Poke use the list or the chat?

**Both, but the list alone stops being enough when it is long.** Follow-ups, 10 people, with today's list of names:

| Where Poke can find the right worker | 10 workers | 1,000 workers |
|---|---:|---:|
| In the list and the chat | 96% | 96% |
| Only in the chat | 76% | 83% |
| Only in the list | 96% | **71%** |
| In neither, so it can't know | 0% | 0% |

When the right worker is hidden, another takes its place at 10. At 1,000 there is no spare, so Poke sees 999 names.
Old tasks in A are like the third row. They never appeared in the chat, so Poke only has the list.

### D. Does it also happen when the old task was in the same chat?

**Yes, accuracy drops in both chats.** In A, the old tasks were never in the chat. Here, Poke handled them
earlier in the same chat, and OpenPoke has since shortened that part to a summary.

| Chat | Workers | Every name (today) | LRU | LRU+BM25 (the fix) | Fix + check |
|---|---:|---:|---:|---:|---:|
| Short: 60 tasks, 10 people | 10 | 95% | 96% | **97%** | 97% |
| Short: 60 tasks, 10 people | 1,000 | 87% | 4% | **92%** | 95% |
| Long: 1,250 tasks, 1 person | 10 | 84% | 89% | **89%** | 91% |
| Long: 1,250 tasks, 1 person | 1,000 | 64% | 0% | **85%** | 92% |

At 1,000 workers, the 5 extra points from the fix in the short chat could be chance. The long chat covers one different person and
different questions. Comparing the two drops can't tell us how much repeated summarization hurts.

### Every combination

**BM25 + check + matter cards does best.** It sends 94% of old tasks to the right worker, against 44% today. 10 people, each
with 1,000 workers, best average first:

| What Poke sees | Old tasks | New tasks | Follow-ups | “Send it” | Average | Cost per 1,000 messages |
|---|---:|---:|---:|---:|---:|---:|
| **BM25 + check + matter cards** | **94%** | 98% | 97% | 97% | **96%** | $0.96 |
| BM25 + matter cards | 92% | 99% | 97% | 91% | 95% | $0.72 |
| LRU + BM25 + matter cards | 90% | 99% | 97% | 99% | 94% | $0.98 |
| LRU + BM25 + check + matter cards | 90% | 98% | 97% | 99% | 94% | $1.32 |
| BM25 + check | 89% | 94% | 95% | 98% | 92% | $0.81 |
| LRU + BM25 + check | 87% | 95% | 98% | 97% | 91% | $1.01 |
| BM25 | 87% | 96% | 94% | 95% | 91% | $0.61 |
| LRU + BM25 | 85% | 96% | 97% | 98% | 90% | $0.76 |
| Every name + check + matter cards | 66% | 96% | 97% | 98% | 81% | $1.40 |
| Every name + check | 63% | 96% | 97% | 96% | 80% | $1.36 |
| LRU + check + matter cards | 61% | 99% | 97% | 98% | 80% | $1.36 |
| LRU + check | 57% | 99% | 97% | 98% | 77% | $1.11 |
| **Every name (today)** | **44%** | 97% | 97% | 96% | **71%** | $1.08 |
| LRU | 0% | 99% | 94% | 98% | 49% | $0.67 |
| LRU + matter cards | 0% | 98% | 93% | 99% | 48% | $0.79 |

The average covers the old tasks, new tasks and follow-ups in A. “Send it” is the [extra check in C](#c). The last column is
what Poke's answers cost. Writing the matter cards costs another $0.27 per 1,000 jobs.

- **BM25 makes most of the difference.** On its own it adds 43 points to old tasks (95% interval 36 to 49), and it is the
  cheapest.
- **Matter cards add 5 points to BM25** (95% interval 1 to 10).
- **The check adds 2 more** (95% interval 0 to 5). It also stops the duplicates on “send it”, where BM25 + matter cards made
  10 in 168 tries.
- **LRU doesn't help with old tasks.** Added to the best combination, it takes away 4 points (95% interval 2 to 7).
- **BM25 without LRU needs the chat for “send it”.** The right worker is almost never on its list then, so Poke has to find the
  name in the chat.
- **The 94% may be a little high**, because the best of 15 was picked on the same 10 people. The 10 unused people haven't been
  run.

LRU+BM25 is still what this page calls the fix. The other sizes and D don't cover BM25 alone or matter cards.

## How it works

1. Ellen's floor lamp is late, so she asks Poke to chase the shop. Poke creates the worker `Ellery Home Order Chase`.
2. Later she writes: "On my late floor lamp order, can it go to the museum rather than home?"
3. The right answer is that same worker. With 10 workers listed, Poke picks it. With 1,000, it makes a new one every time.

In A, each person has 30 questions covering 15 old tasks, 10 new tasks and 5 follow-ups. Each is asked three times at
every size. The message and chat stay the same as the list changes. Only the first handoff is judged. Workers are
stand-ins, so no email is sent.

## Details for each experiment

Each person has a fixed set of workers, and Poke can reach any of them by exact name. For each question, the benchmark picks
10 to 1,000 of them for Poke to choose from. In A, they always include the right worker for an old task or a follow-up. In D,
five questions share the same ones, which include the right worker for all five. A short list can still leave that worker out.

### A

- **Today, old tasks get 35 points worse** from 10 to 1,000 workers (95% interval 28 to 42). All 10 people got worse. Of the 150
  questions, 73 got worse and none got better.
- **Today, Poke mostly makes duplicates.** Of the 450 tries at 1,000 workers, 197 were right, 163 made a new worker for an old
  task, 63 went to a wrong worker and 5 went to the right one plus another. In the other 22, Poke asked which task was meant,
  which also counts as wrong.
- **The fix adds 41 points at 1,000 workers** (95% interval 34 to 47). Of the 450 tries, 382 were right. In 36 of the 68 misses the
  right worker wasn't on the short list. In the other 32 it was, and Haiku still got it wrong.
- **The fix still slips by 9 points** from 10 to 1,000 workers (95% interval 4 to 14).
- **The gain starts even at 10 workers.** Every list shows the same 10 workers. The short lists score 94% to 96%
  against 78%. The cards add detail and reorder the workers, so this comparison can't separate those effects.
- **LRU leaves out the right worker in all 450 tries at 1,000 workers.** Poke makes a duplicate in 379, picks another worker
  in 29 and picks nobody in 42.
- **Past requests help identify the worker.** Searching what each worker was told to do puts the right one first for
  77% of old tasks at 1,000 workers and in the top 10 for 92%. The full list shows names alone.
- **New tasks need watching.** At 1,000 workers, Haiku gave a new task to an existing worker in 13 of 300 tries with the fix
  and 8 of 300 with every name. The accuracy gap between lists was 1.7 points in favour of every name (95% interval -1.3 to 5).
- **Cost depends on caching.** In [this run](results/haiku.jsonl) with a warm cache, the fix used 46.2% fewer input tokens
  and cost 1.3% less at 1,000 workers. With every name, 98.8% of input tokens came from the cache. Across all five sizes
  in A, the fix used 17.1% fewer input tokens and cost 7.3% less.
- **A weak name match predicts a larger drop today.** For 47 of the 150 old tasks, matching words against all 1,000 names finds
  the right worker. There, Poke goes from 99% to 84%. For the other 103, it goes from 69% to 26%.

![Old tasks: share of right handoffs by number of workers, with every name, LRU, LRU+BM25 and the check](example/fix/a/lists.svg)

### C

- When listed, the right worker appears near the start, the middle and the end in turn. The other names are shuffled.
- **With only the list to go on, Poke gets 25 points worse** (95% interval 16 to 34).
- **Poke guesses instead of asking.** With neither source it still handed the work over in 250 of 252 tries. A new worker is fair
  there, but it picked a wrong one in 6 of 126 tries with 10 names shown and in 42 of 126 with 999.
- **An extra check: "That looks good, send it."** after 56 different drafts. Poke picks the right draft 96% to 99% of the time with
  every list in A's table, at both sizes. All lists start from the workers that existed when the draft was made: 10 of them, or
  all 991 to 1,000.

### D

- The short chat is the last 60 tasks of the 10 test people, with 150 questions. The long one is all 1,250 tasks of one other
  person, with 45 questions.
- **Today, Poke gets worse in both.** By 7 points in the short chat (95% interval 4 to 10) and by 21 in the long one, which is one
  person and has no interval.
- **At 1,000 workers the fix adds 5 points in the short chat** (95% interval -2 to 10) and 21 in the long one.
- **The summary helps while it still mentions the task.** It did so for 141 of 150 tasks in the short chat. Without those lines, Poke
  drops from 87% to 53% with 1,000 workers. In the long chat it mentioned only 11 of 45.
- **A long list does little harm when the original request is in view.** With the request and its worker's name put back, Poke
  gets 99% with 1,000 workers in both chats.

[chronology.md](chronology.md) explains how D works. The files behind every table are in [example](example), and those for the
short lists in [example/fix](example/fix).

## Switch the fix on

It is off by default. Set `OPENPOKE_RECENT_AGENTS_LIMIT=10` and `OPENPOKE_MATCHING_AGENTS_LIMIT=10` in `.env`. With only the
first, you get LRU. With only the second, BM25 shows up to 10 matches and can show fewer, even zero.

- A worker that is both recent and a good match is shown once. If two match equally well, the newer one wins.
- Poke is told how many workers are hidden, and can still reach any of them by exact name.

### Check before creating a worker (experimental)

Set `OPENPOKE_SIMILAR_AGENTS_LIMIT=5` as well. When Poke proposes a new worker, OpenPoke can show up to five existing
workers that match the message and proposed name. Poke can choose an existing worker or confirm a new one. This check
doesn't fire when Poke picks the wrong existing worker.

Parallel proposals use the same roster and history from before any handoff in that batch. Poke gets one round of
suggestions per turn. Any work it sends after that counts as its answer. If it sends none, the chat shows its new reply
or draft. A blank message or a repeat of an earlier acknowledgement alone leads to a failure notice. A distinct final
reply reaches the user even after a progress update, whether or not it ends in a question mark.
The benchmark scores completed handoffs even if the model then refuses or hits a token limit. With no handoff, the
turn counts as a miss.

**We leave the check off.** In the runs below it cost more and the evidence for a benefit was mixed. They predate the reply
handling changes above. [Every combination](#every-combination) tests the current version. At 1,000 workers, here is how often
Poke routed an old task to its owner alone.

| Experiment | Fix alone | Fix + check | Difference in points (95% interval) | Correct when suggestions appeared |
|---|---:|---:|---:|---:|
| A | 382/450 | 391/450 | +2.0 (−0.9 to +4.7) | 9/48 |
| D, short chat | 415/450 | 426/450 | +2.4 (+0.4 to +4.4) | 10/21 |
| D, long chat | 115/135 | 124/135 | +6.7 (one person) | 1/11 |

The model answered separately in each run. In D's long chat the 124 attempts without suggestions went from 112 to 123
correct, and the 11 with suggestions went from 3 to 1. In the short chat, the 21 attempts with suggestions went from
0 to 10 correct, and the other 429 from 415 to 416. Poke's initial choice determines which attempts get suggestions,
so these breakdowns alone can't tell us how much the suggestions helped.

- **In A, the check showed the right worker in 32 of 48 attempts.** Poke chose that worker alone in 9 of those 32.
  Across all 48, Poke created a new worker 38 times. The score counts 36 as duplicates and two as “right plus extra”
  because Poke also contacted the right worker.
- **New tasks scored 1.3 points lower in A** (95% interval −3.3 to +0.7).
- **Messages in A cost 38% more on average** ($0.00107 against $0.00078). Most of that comes from new tasks, where Poke nearly
  always has to answer twice.

An earlier pilot with two people and 1,000 workers used a first version of the check. Old tasks went from 73 to 77 right out of
90, too few to show a gain. Its answers are kept apart, and `score --historical-check` rebuilds them.

### Matter cards (experimental)

`OPENPOKE_MATTER_CARDS=1` enables a background summarizer after worker jobs, including reminders. This can incur
additional model charges. When a card exists, the short list shows it and BM25 searches the worker's name and card.
Until the first successful update, the short list uses the usual request and result previews.

The writer includes the reminder instructions and the worker's report. It accepts a complete four-field response only
if the worker log is still the same and unchanged. If the model stops early, the old card remains and the next job
retries the missed entries. A late response cannot restore a cleared log or overwrite a newer card.

**The scores are in [Every combination](#every-combination).** All other tables use the original request and result logs. The
repository excludes the answers from an earlier two-person matter-card pilot.

**What A can measure.** In the ten-person test, all 150 old-task owners have exactly one recorded request and no
recorded result. A can test whether a card makes that request easier to find or recognize. It cannot tell us whether a
card preserves status changes or later handoffs. Across the full 10,000-worker pool, only 235 of 11,112 jobs have
a recorded report. The others provide just the instructions. D has no matter-card replay yet.

The replay updates a worker's card after each job. A report that triggers a new request in the same minute closes the
earlier job first. Each question uses the latest card available strictly before its timestamp. A refusal, truncated reply
or malformed card leaves the previous card in place, or the usual previews if there is no card yet.

### How the combinations work

With `--list all`, A and the draft follow-ups in C compare **15 distinct configurations** on the same people and
questions. In `--list`, `names` is every name, `+check` is the check and `+cards` is matter cards.

- `names+check` and `names+check+cards` both show every name on the initial page. The latter uses matter cards only
  to find and describe up to five suggestions when Poke proposes a new worker. With the check disabled, cards have
  no effect on the names-only page, so that case shares the control.
- LRU selects ten recently used workers. BM25 alone selects zero to ten matches. Together they select 10 to 20
  distinct workers. For these lists, `+cards` changes the displayed details and the text searched by BM25, including
  during the check when enabled.
- For the ten people, the writer made 11,107 matter cards. Another 5 replies were rejected.
- [Run it](#run-it) gives the commands for individual settings and the full comparison.

### Upgrading existing worker logs

This happens at startup even with short lists off. Each exact worker name now has its own log, including names that
differ only in case or punctuation. OpenPoke copies an old log only if exactly one worker in the roster at upgrade
matches it. Logs with no match or multiple matches stay unassigned, even if the roster changes later.

If a copy fails, the original worker can still read the old file alongside new entries. OpenPoke retries at the next
startup. Stop older servers before upgrading. The old files stay on disk, but later appends to them are outside the
migration. Clearing history removes both versions and temporary copies. If an old file can't be deleted, OpenPoke
reports the error and keeps it out of future migrations. Retry clearing history once the file can be deleted.

## How A–C are made

1. **Plan.** Each person gets 1,250 tasks over 21 months. Every date and right answer is fixed before anything is written.
2. **Write.** Haiku and Sonnet 5.6 write the messages from the plan, without seeing any worker's name.
3. **Name.** OpenPoke's own Poke names a worker for each task. The last 60 tasks are played as one chat, with OpenPoke's own
   summaries, and that chat is the conversation used in the test.
4. **Check.** Sonnet 5.6 and GPT-5.6 Luna Pro each say where a message belongs, without seeing the plan. A question only counts
   if both agree with the plan.

The 25 people are split into three groups: 10 for the test, 5 for trying things out, and 10 that stay unused until a fix is
finished, so that it can be checked on people nobody has looked at.

## What keeps it honest

- **Each question is compared with itself** at every size.
- **An agent that never changes its answer never changes its score.** `offline` checks this and fails otherwise.
- **Simple rules don't pass.** With 1,000 workers, always making a new one gets 33% of all questions, and always picking the last
  one on the list gets 3%.
- **C can tell habits apart.** A fake Poke that reads only the list gets 0% once the worker isn't on it, and one that reads only
  the chat gets 0% once the task isn't in it. See [rules.csv](example/test/rules.csv).
- **It finds a drop that was planted.** A test gives a stand-in model a known error rate at each size, and the benchmark has to
  measure it.
- **An unfinished run gives no result**, and saved answers only count while the request that produced them is unchanged.

## Limits

- **The fix hasn't had its final check.** We already knew that word search does well on these 10 people before building it. The 10
  unused people are there to confirm it, and haven't been run. The same goes for the best combination.
- The search matches words, not meaning, so it misses a message that describes a task in different words.
- In A and C, the short lists show a latest result only for tasks still in the chat. In D they show one for old tasks too. In the
  short chat, 2 of the 1,170 results are left out because it is unclear which worker sent them.
- The people are made up, Claude writes their messages, and only one model is tested.
- No person has reviewed the questions yet, only the two checkers.
- With names alone in A, Poke missed 21 of the 150 old-task questions on every try at every size, even with just 10 names.
- Poke names most workers without seeing a list, so it can't reuse one at that point. Tasks that end up sharing a worker are
  not asked about. In D's long chat, 138 of the 1,038 workers had several tasks.
- Most old tasks have only a few truly similar workers among the 1,000. Someone who uses the same few firms a lot could have it
  harder.
- C has 42 follow-ups that are easy to match by their words, and 56 drafts. What counts is the pattern over its rows.
- In D's long chat, [unresolved drafts piled up](chronology.md#unresolved-drafts-in-the-long-chat) as the scripted user
  moved on without answering clarification requests. Compare list sizes within each chat. The two chats also differ in
  people and questions, so their results can't isolate the effect of repeated summarization.
- Putting back the request and the worker's name nearly gives the answer away. 99% is a ceiling, not what a fix would score.

## Run it

Free. This installs what is needed, rebuilds every result from the saved answers and runs the tests:

```bash
python -m pip install -r server/requirements.txt pytest
python -m evals.overload score --people test
python -m evals.overload offline --people test
python -m evals.overload score --experiment D --chat short
python -m evals.overload score --experiment D --chat long --people ellen
python -m evals.overload score --published-check --people test --experiment A C --list LRU LRU+BM25 LRU+BM25+check
python -m evals.overload score --published-check --experiment D --chat short --list LRU LRU+BM25 LRU+BM25+check
python -m evals.overload score --published-check --experiment D --chat long --people ellen --list LRU LRU+BM25 LRU+BM25+check
python -m evals.overload score --historical-check --people ellen dwayne --arms 1000 --list LRU+BM25 LRU+BM25+check
python -m evals.overload score --people test --arms 1000 "1000, same message" --list all
python -m pytest -q tests
```

Two versions of the check shared a cache key. `score --published-check` verifies each trial's input and the complete
set of archived check answers against commit `4558255` (4,836 for A+C, 900 for D short and 675 for D long).
Use the full commands above. Both archive flags are for offline scoring only. Ordinary `score` and `run` use the
current check protocol. **A paid run with the check enabled would buy new answers** even if the old answers are present.
Current answers are only saved for [every combination](#every-combination) at 1,000 workers.

Also free. This tries every step of A–C with stand-in models. [D has its own](chronology.md#run-a-free-rehearsal):

```bash
python -m evals.overload make --rehearse --people ellen --cap 100
python -m evals.overload offline --rehearse --people ellen
python -m evals.overload run --rehearse --people ellen --cap 100
python -m evals.overload run --rehearse --people ellen --cap 100 --experiment A C --list LRU LRU+BM25
python -m evals.overload cards --rehearse --people ellen --cap 100
python -m evals.overload run --rehearse --people ellen --cap 100 --arms 1000 "1000, same message" --list all
```

Paid. These need `ANTHROPIC_API_KEY` and `OPENROUTER_API_KEY` (only for the second checker) in `.env`:

```bash
python -m evals.overload make --paid --people test --cap 35
python -m evals.overload run --paid --people test --cap 35
```

The following **paid** commands compare [every combination](#every-combination) at 1,000 workers in A and all workers
available at each draft in C. Both use only `ANTHROPIC_API_KEY`. The ten-person plan covers 11,112 card updates
and 16,020 routing trials (1,068 per configuration). All of them are saved here, so these commands buy nothing unless
something they depend on changes. The example sets a shared $20 cumulative spending limit, including earlier spending.
The actual cost depends on caching and extra model calls.

```bash
python -m evals.overload cards --paid --people test --cap 20
python -m evals.overload run --paid --people test --cap 20 --arms 1000 "1000, same message" --list all
```

The `cards` command fails if any worker is missing. Setup, request and storage errors stay retryable. After fixing
the cause, repeat the command to reuse completed workers. Each worker's updates form one job for resumption, so
an interrupted worker can repeat earlier calls. Scoring checks the response count, card format, timestamps,
coverage and replayed worker logs. Changes to the card writer, acceptance rules or provider request settings
invalidate older card caches.

| What it cost | Make | Ask Haiku | Total |
|---|---:|---:|---:|
| A–C, pilot with 2 people | $2.40 | $2.00 | $4.40 |
| A–C, test with 10 people | $13.90 | $10.85 | $24.75 |
| D, short chat, 10 people | $4.59 | $3.10 | $7.69 |
| D, long chat, 1 person | $15.93 | $3.17 | $19.10 |
| Both short lists, in A, C and D | – | $9.29 | $9.29 |
| Check before creating, pilot with 2 people | – | $0.33 | $0.33 |
| Check before creating, in A, C and D | – | $5.91 | $5.91 |
| Every combination, at 1,000 workers in A and C | $2.98 | $13.28 | $16.26 |

- `--people` takes `test`, `reserve`, `development`, `all` or single names. `--experiment A C` runs only those experiments, and
  `--tries` sets how often each question is asked (3 by default, which is also the most).
- `--list LRU LRU+BM25` compares the short lists with every name, for `--experiment A C` or for D. In C it covers only the "send
  it" check, and starts every list from the workers that existed when the draft was made. Without it, that check uses one fixed
  list, which gives the same 97% and 96%.
- `--list` takes one or more [combinations](#every-combination), such as `--list names+check names+check+cards`.
  Lists with `+cards` require the `cards` command first. For D, specify lists without `+cards` explicitly, since
  `--list all` includes the card variants.
- `--cap` counts everything ever spent here, not only this run. Each request is written to `spending.jsonl` at its highest likely
  price before it is sent, and at its real price afterwards.
- Only one run can use the spending record at a time. Before resuming, check `spending.jsonl` and the remaining budget.
  Rerunning the same command reuses saved answers for unchanged jobs. **An interrupted job can repeat paid calls.**
  A–C saves each person's 60-task chat as one job, so an interrupted chat can restart from the beginning.
- The pilot's two people, Ellen and Dwayne, are for trying things out. With every name, their old-task scores fell from
  73% to 38%. Use `score --people ellen dwayne` for that comparison. The separate `--historical-check` command above
  only scores the original pilot. New runs use the updated check.

To have people check the questions, give them only `prompts.jsonl` from the first command. They answer with lines such as
`{"id": "...", "answer": "<worker name>"}`, or `NEW` or `AMBIGUOUS`, and the second command grades them:

```bash
python -m evals.overload review --people test --out evals/overload/reports/blind
python -m evals.overload review --people test --out evals/overload/reports/blind --answers one.jsonl two.jsonl
```
