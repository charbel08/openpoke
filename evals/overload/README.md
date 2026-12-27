# Does Poke get worse as its list of workers grows?

OpenPoke keeps workers around so Poke can return to them later. By default, Poke sees every worker's name when deciding
where to send a message. This benchmark measures how often it picks the right worker as the pool grows from 10 to 1,000,
and whether a shorter list helps. It tests Claude Haiku 5.5 on made-up people.

**The biggest drop is on old tasks.** When the list grows from 10 to 1,000 names, Poke picks the right worker 44% of the
time, down from 78%. **With BM25 + check + matter cards, the method we chose, it gets [91%](#every-combination)
right at 1,000 workers.** LRU+BM25, a simpler method that we tested at every size, gets **85%**.

**The chosen method also passed a [final check](#final-check-on-10-new-people).** On 10 people we had never used, it got 91% again,
against 48% with every name.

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
| **BM25** | Up to 10 workers whose name and past requests best match the message. |
| **LRU+BM25** | Both of those lists, counting each worker once, so at most 20 workers. |

| Added to a list | What it does |
|---|---|
| **Check** | Before Poke creates a worker, shows it up to 5 existing ones that may already have the task. |
| **Matter cards** | Shows and searches a four-line summary of what each worker is handling, instead of the previews below. |

**We chose BM25 + check + matter cards**, which had the highest average of the [15 combinations](#every-combination) we tried.
We ran A and D earlier, so they compare LRU and LRU+BM25. Their check columns are
[archived results](#check-before-creating-a-worker-experimental) from commit `4558255`. D's long chat also has the chosen method.

Without matter cards, a short list gives each worker's name and last use, plus previews of its first request and latest
result when available.

## Results

The tables show how often Poke gave the message to the right worker and nobody else. Higher is better. “Workers” counts
the pool before shortlisting. The full registry stays fixed, and Poke can still reach a hidden worker by exact name.

### A. Does Poke get worse as workers pile up?

**Yes, and LRU+BM25 prevents most of it.** Old tasks, 10 people:

| Workers | Every name (today) | LRU | LRU+BM25 | LRU+BM25 + check |
|---:|---:|---:|---:|---:|
| 10 | 78% | 95% | **94%** | 96% |
| 30 | 69% | 26% | **94%** | 94% |
| 100 | 61% | 5% | **93%** | 93% |
| 300 | 51% | 0% | **88%** | 90% |
| 1,000 | 44% | 0% | **85%** | 87% |

From 10 to 1,000 workers, new tasks slip from 99.3% to 97.3% with every name and from 99.3% to 95.7% with LRU+BM25.
Follow-ups score at least 94% with each of these lists at every size. Across all three kinds of message, the average at
1,000 workers is 71% today, 49% with LRU and **90%** with LRU+BM25. Adding the check makes it 91%, but messages then
[cost 38% more](#check-before-creating-a-worker-experimental) on average.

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

| Chat | Workers | Every name (today) | LRU | LRU+BM25 | LRU+BM25 + check |
|---|---:|---:|---:|---:|---:|
| Short: 60 tasks, 10 people | 10 | 95% | 96% | **97%** | 97% |
| Short: 60 tasks, 10 people | 1,000 | 87% | 4% | **92%** | 95% |
| Long: 1,250 tasks, 1 person | 10 | 84% | 89% | **89%** | 91% |
| Long: 1,250 tasks, 1 person | 1,000 | 64% | 0% | **85%** | 92% |

At 1,000 workers, the 5 extra points from LRU+BM25 in the short chat could be chance. The long chat covers one different
person and different questions. Comparing the two drops can't tell us how much repeated summarization hurts.

**The chosen method barely drops in the long chat.** The same 45 old tasks, 1 person, 3 tries each:

| Workers | Every name (today) | BM25 + check + matter cards |
|---:|---:|---:|
| 10 | 84% | **96%** |
| 30 | 79% | **96%** |
| 100 | 76% | **95%** |
| 300 | 71% | **95%** |
| 1,000 | 64% (86 of 135) | **93%** (125 of 135) |

- **It clearly beats every name here, but only ties with LRU+BM25 + check**, which got 92%.
- **It is one person, and one we also used while developing the cards.** 8 of the 45 questions are about tasks she was asked about then,
  in another chat. On the other 37, the chosen method gets 91% and every name 59%.
- **6 of the 10 misses come from two questions** whose words don't match the right worker, so BM25 didn't list it.
- We wrote down how to read the result before any answer existed. The files are in [example/fix/chosen-d-long](example/fix/chosen-d-long).

### Every combination

**We chose BM25 + check + matter cards.** The [cards changed](#matter-cards-experimental) after we compared all 15
combinations, so we ran the chosen method again, on the same people and questions:

| BM25 + check + matter cards | Old tasks | New tasks | Follow-ups | “Send it” (C) | A average | Routing cost per 1,000 in A |
|---|---:|---:|---:|---:|---:|---:|
| **Current code** | **91%** (409 of 450) | 98% | 97% | 97% | **94%** | $1.042 |
| When we compared all 15 | 94% (425 of 450) | 98% | 97% | 97% | 96% | $1.004 |

**Use the 91%. The 94% was mostly a lucky run.** Every run writes the cards again in slightly different words, and BM25 needs
the exact word. To measure that, we wrote each old-task worker's card 10 more times with the instructions from the first
comparison and 10 times with the current ones, and asked each question once per card:

| Instructions for writing cards | Average | Lowest and highest of the 10 sets |
|---|---:|---:|
| Current | **90.9%** | 88% to 93% |
| First comparison | 92.4% | 89% to 95% |

The other 1.5 points may come from two sentences we added, which say that a draft doesn't count as sent. The evidence is
borderline (95% interval for the change −3.7 to +0.5 over questions, −3.1 to −0.1 over people). We keep them, because they
are there to stop a card from calling an unsent email sent. [repeats.csv](example/fix/chosen/repeats.csv) has the result of
each question. It records a one-off test that no command here rebuilds.

The next two combinations scored 92% and 90% in the first comparison, so we can't be sure that this one beats them.

An earlier version of the new cards got 88%. Its writer wasn't told to leave out how a worker should do its job, and 27% of
its cards mentioned sending, against 11% now. We put that instruction back after seeing the score, so this 91% isn't an
independent check. The [final check](#final-check-on-10-new-people) is.

The table below is the archived comparison at `615dabb`. Only the chosen method has been run again since.

| What Poke sees | Old tasks | New tasks | Follow-ups | “Send it” (C) | A average | Routing cost per 1,000 in A |
|---|---:|---:|---:|---:|---:|---:|
| **BM25 + check + matter cards** | **94%** | 98% | 97% | 97% | **96%** | $1.004 |
| BM25 + matter cards | 92% | 99% | 97% | 91% | 95% | $0.723 |
| LRU + BM25 + matter cards | 90% | 99% | 97% | 99% | 94% | $0.995 |
| LRU + BM25 + check + matter cards | 90% | 98% | 97% | 99% | 94% | $1.392 |
| BM25 + check | 89% | 94% | 95% | 98% | 92% | $0.844 |
| LRU + BM25 + check | 87% | 95% | 98% | 97% | 91% | $1.069 |
| BM25 | 87% | 96% | 94% | 95% | 91% | $0.617 |
| LRU + BM25 | 85% | 96% | 97% | 98% | 90% | $0.775 |
| Every name + check + matter cards | 66% | 96% | 97% | 98% | 81% | $1.167 |
| Every name + check | 63% | 96% | 97% | 96% | 80% | $1.119 |
| LRU + check + matter cards | 61% | 99% | 97% | 98% | 80% | $1.472 |
| LRU + check | 57% | 99% | 97% | 98% | 77% | $1.211 |
| **Every name (today)** | **44%** | 97% | 97% | 96% | **71%** | $0.786 |
| LRU | 0% | 99% | 94% | 98% | 49% | $0.687 |
| LRU + matter cards | 0% | 98% | 93% | 99% | 48% | $0.798 |

**Cost and accuracy use the same 900 attempts in A** per configuration. Ten people each had 1,000 workers. There
were 450 attempts on old tasks, 300 on new ones and 150 on follow-ups. “Send it” covers 168 attempts on 56 drafts
in C. The [cost breakdown](example/fix/combinations/costs.csv) includes every routing call at the recorded cache rates.
Writing cards cost another $0.27 per 1,000 jobs in this run.

- **In A, the highest-scoring configuration cost 28% more to route than showing every name** (33% more in the new run). Pooling A and C reverses
  that comparison ($0.963 against $1.083 per 1,000). With every name, 98.8% of A's input tokens came from cache,
  compared with 41.8% for C's drafts.
- **BM25 alone** gained 42.9 percentage points on old tasks over every name, at the lowest routing cost in A.
  Matter cards added 5.3 points to BM25 (95% interval 1.1 to 9.6). Adding LRU to BM25 + check + cards lowered
  old-task accuracy by 4.2 points (1.8 to 7.1).
- **The check** on top of BM25 + cards raised the observed old-task score from 414 to 425 correct (+2.4 points,
  95% interval 0.2 to 4.9). On the 26 attempts where suggestions appeared, the two runs scored 5 and 11.
  On the other 424 they scored 409 and 414.
- **On drafts, BM25 + cards** produced 10 duplicates without the check and zero with it. Only three of those ten paired attempts showed
  suggestions in the checked run. The other seven routed correctly without suggestions. The model answered separately
  in each run, so the [paired counts](example/fix/combinations/checks.csv) cannot establish how many duplicates
  the check prevented.
- **Where the name appeared.** The initial BM25 lists included the draft owner in 0 of 168 attempts without cards and
  3 of 168 with cards. The conversation also contained the name. With BM25 + check + cards, suggestions supplied a
  missing owner in nine attempts and Poke chose it in all nine. These runs cannot isolate reliance on chat.

The intervals compare pairs of configurations and resample whole people. We selected the highest average on the
same ten people across 15 configurations. The intervals do not adjust for that selection, which is why we ran the
final check below on other people. BM25 alone and matter cards weren't run at A's other sizes. In D, only the chosen method was,
in the long chat.

### Final check on 10 new people

**The chosen method holds up.** We kept 10 people aside until we had chosen a method, then tested it on them once, at 1,000
workers, with no changes:

| 10 new people | Every name (today) | BM25 + check + matter cards | Change |
|---|---:|---:|---:|
| **Old tasks** | 48% (216 of 450) | **91%** (409 of 450) | **+43 points** |
| New tasks | 98% (293 of 300) | 98% (294 of 300) | 0 |
| Follow-ups | 92% (138 of 150) | 90% (135 of 150) | −2 |
| A average | 72% | **93%** | +21 |
| “Send it” (C) | 99% (151 of 153) | 100% (153 of 153) | +1 |
| Routing cost per 1,000 in A | $0.792 | $1.018 | +28% |

- **All 10 people improved on old tasks.** The 95% interval for the gain is 31 to 56 points, resampling whole people. The 91% itself
  could be anywhere from 87% to 95%.
- **Follow-ups are too close to call.** The 95% interval for the change is −7 to +3 points.
- **The first 10 people also got 409 of 450.** That is a coincidence. These are different people, questions and answers, and the
  mistakes differ: 7 duplicates here against 21 there.
- We wrote down how to read the result before any answer existed. Each question was asked 3 times, as before, and nobody was left out.
- The files are in [example/fix/reserved](example/fix/reserved).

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
- **LRU+BM25 adds 41 points at 1,000 workers** (95% interval 34 to 47). Of the 450 tries, 382 were right. In 36 of the 68
  misses the right worker wasn't on the short list. In the other 32 it was, and Haiku still got it wrong.
- **LRU+BM25 still slips by 9 points** from 10 to 1,000 workers (95% interval 4 to 14).
- **The gain starts even at 10 workers.** Every list shows the same 10 workers. The short lists score 94% to 96%
  against 78%. The cards add detail and reorder the workers, so this comparison can't separate those effects.
- **LRU leaves out the right worker in all 450 tries at 1,000 workers.** Poke makes a duplicate in 379, picks another worker
  in 29 and picks nobody in 42.
- **Past requests help identify the worker.** Searching what each worker was told to do puts the right one first for
  77% of old tasks at 1,000 workers and in the top 10 for 92%. The full list shows names alone.
- **New tasks need watching.** At 1,000 workers, Haiku gave a new task to an existing worker in 13 of 300 tries with
  LRU+BM25 and 8 of 300 with every name. The accuracy gap between lists was 1.7 points in favour of every name (95% interval
  -1.3 to 5).
- **Cost depends on caching.** In [this run](results/haiku.jsonl) with a warm cache, LRU+BM25 used 46.2% fewer input
  tokens and cost 1.3% less at 1,000 workers. With every name, 98.8% of input tokens came from the cache. Across all five sizes
  in A, LRU+BM25 used 17.1% fewer input tokens and cost 7.3% less.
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
- **At 1,000 workers LRU+BM25 adds 5 points in the short chat** (95% interval -2 to 10) and 21 in the long one.
- **The summary helps while it still mentions the task.** It did so for 141 of 150 tasks in the short chat. Without those lines, Poke
  drops from 87% to 53% with 1,000 workers. In the long chat it mentioned only 11 of 45.
- **A long list does little harm when the original request is in view.** With the request and its worker's name put back, Poke
  gets 99% with 1,000 workers in both chats.

[chronology.md](chronology.md) explains how D works. The files behind every table are in [example](example), and those for the
short lists in [example/fix](example/fix).

## Switch it on

Everything is off by default. For the method we chose, set these in `.env`:

```bash
OPENPOKE_MATCHING_AGENTS_LIMIT=10
OPENPOKE_SIMILAR_AGENTS_LIMIT=5
OPENPOKE_MATTER_CARDS=1
```

They turn on BM25, the check and matter cards, in that order.

For LRU+BM25, set `OPENPOKE_RECENT_AGENTS_LIMIT=10` and `OPENPOKE_MATCHING_AGENTS_LIMIT=10` instead. With only the first, you
get LRU. With only the second, BM25 shows up to 10 matches and can show fewer, even zero.

- A worker that is both recent and a good match is shown once. If two match equally well, the newer one wins.
- Poke is told how many workers are hidden, and can still reach any of them by exact name.

### Check before creating a worker (experimental)

Set `OPENPOKE_SIMILAR_AGENTS_LIMIT=5`. When Poke proposes a new worker, OpenPoke can show up to five existing
workers that match the message and proposed name. Poke can choose an existing worker or confirm a new one. This check
doesn't fire when Poke picks the wrong existing worker.

Parallel proposals use the same roster and history from before any handoff in that batch. Poke gets one round of
suggestions per turn. Any work it sends after that counts as its answer. If it sends none, the chat shows its new reply
or draft. A blank message or a repeat of an earlier acknowledgement alone leads to a failure notice. A distinct final
reply reaches the user even after a progress update, whether or not it ends in a question mark.
The benchmark scores completed handoffs even if the model then refuses or hits a token limit. With no handoff, the
turn counts as a miss.

**With LRU+BM25, the check isn't clearly worth its cost.** In the runs below it cost more and the evidence for a benefit was
mixed. The method we chose includes it because that combination scored highest. These runs predate the reply handling
changes above. [Every combination](#every-combination) uses the later check with the original card writer.
The table counts old tasks routed to their owner alone at 1,000 workers.

| Experiment | LRU+BM25 | LRU+BM25 + check | Difference in points (95% interval) | Correct when suggestions appeared |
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

`OPENPOKE_MATTER_CARDS=1` enables background card updates after worker jobs, including reminders. When a card exists,
the short list shows it and BM25 searches the worker's name and card. Otherwise, Poke sees the usual request and
result previews.

**Why draft handling changed.** In the [archived study](#every-combination), 19 of 56 draft owners' cards explicitly
claimed in the Status field that an email had gone out while the conversation still awaited approval. We reviewed
the last card strictly before each approval. The [evidence](example/fix/combinations/draft_status.csv) includes
the instructions, worker report, chat replies and the exact claim. The count excludes ambiguous statements and
claims outside Status. It describes these 56 cases alone.

Across the four LRU variants using cards, all 228 attempts for those 19 drafts routed to the right worker.
The score measures the first handoff. It cannot tell us whether the card is accurate or a subsequent action is safe.
The benchmark workers never actually send email.

**Current behavior.** When a worker report starts with `To:` and `Subject:` headers and no delivery confirmation,
OpenPoke writes the card's Status line itself. It gives the recipient, the subject and the report time, and says that
sending is unconfirmed, even if a later instruction says to send. The model still writes the other three lines, so the
card keeps what the worker did before. The short list, the suggestions and the next update correct the Status line of
older cards in the same way. All 56 recorded draft cases pass this offline check. The other lines and free-form reports
still rely on the model, so other summary errors remain possible.

Model-written updates can incur charges. The writer accepts a complete four-field response only if the worker log
is unchanged. If the model stops early, the old card remains and the next job retries the missed entries. A late
response cannot restore a cleared log or overwrite a newer card.

**What A can measure.** In the ten-person test, all 150 old-task owners have exactly one recorded request and no
recorded result. A can test whether a card makes that request easier to find or recognize. It cannot tell us whether a
card preserves status changes or later handoffs. Across the full 10,000-worker pool, only 235 of 11,112 jobs have
a recorded report. The others provide just the instructions. D's long chat has more to go on: 2,084 results for its 2,109 requests.

The replay updates a worker's card after each job. A report that triggers a new request in the same minute closes the
earlier job first. Each question uses the latest card available strictly before its timestamp. A refusal, truncated reply
or malformed card leaves the previous card in place, or the usual previews if there is no card yet.

### How the combinations work

With `--list all`, A and the draft follow-ups in C compare **15 distinct configurations** on the same people and
questions. The control shows every name. Add `--list names+check` to enable suggestions alongside that control.
The suffix `+cards` enables matter cards.

- `names+check` and `names+check+cards` both show every name on the initial page. The latter uses matter cards only
  to find and describe up to five suggestions when Poke proposes a new worker. With the check disabled, cards have
  no effect on the names-only page, so that case shares the control.
- LRU selects ten recently used workers. BM25 alone selects zero to ten matches. Together they select 10 to 20
  distinct workers. For these lists, `+cards` changes the displayed details and the text searched by BM25, including
  during the check when enabled.
- In the archived comparison, the writer made 11,107 matter cards. Another 5 replies were rejected.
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

The 25 people are split into three groups: 10 for the test, 5 for trying things out, and 10 that stayed unused until we had
chosen a method, for the [final check](#final-check-on-10-new-people).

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

- **The final check covers only the chosen method against every name, at 1,000 workers.** It doesn't confirm the order of the other
  combinations. Those 10 people have now been used, so a new method would need new people for its own final check.
- **After an email draft, a card's Status line covers only the draft.** Earlier progress, such as a promised refund, drops
  out of that line. The other three lines and the worker's own log keep the rest.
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
python -m evals.overload score --published-combinations
python -m evals.overload score --people test --arms 1000 "1000, same message" --list BM25+check+cards
python -m evals.overload score --people reserve --arms 1000 "1000, same message" --list BM25+check+cards
python -m evals.overload score --experiment D --chat long --people ellen --list BM25+check+cards
python -m pytest -q tests
```

Two versions of the check shared a cache key. `score --published-check` verifies each trial's input and the complete
set of archived check answers against commit `4558255` (4,836 for A+C, 900 for D short and 675 for D long).
Use the full commands above. All archive flags are for offline scoring only.

`score --published-combinations` verifies the ten frozen people, the original card histories and all 16,020 matching
answers from `615dabb`. It rebuilds the historical prompts with the original cards, including their errors, and writes
the [scores, costs, check breakdown and draft review](example/fix/combinations). Ordinary `score` and `run` use the
current writer and check protocol. They cannot substitute archived card scores for a fresh evaluation. The three commands
after it rebuild the [current scores of the chosen method](example/fix/chosen), its [final check](example/fix/reserved) and its
[run in D's long chat](example/fix/chosen-d-long).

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
and 16,020 routing trials (1,068 per configuration). **These commands can incur new charges.** The archived cards
and trials with cards or the check are incompatible with this version. Every card update is one model call. The example
sets a shared $20 cumulative spending limit, including earlier spending. The actual cost depends on caching and extra
model calls.

```bash
python -m evals.overload cards --paid --people test --cap 20
python -m evals.overload run --paid --people test --cap 20 --arms 1000 "1000, same message" --list all
```

The final check used `make`, `cards` and `run` with `--people reserve`, and `--list BM25+check+cards` instead of `all`.
The long chat used `cards` and `run` with `--experiment D --chat long --people ellen`, and the same list.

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
| Every combination at `615dabb`, additional spending | $2.98 | $13.28 | $16.26 |
| The chosen method again, with both versions of the new cards | $6.15 | $2.23 | $8.38 |
| Writing the old-task cards 20 more times | $0.74 | $2.35 | $3.09 |
| Final check, 10 new people | $15.08 | $2.20 | $17.28 |
| The chosen method in D's long chat | $0.92 | $0.67 | $1.59 |

The combination run added 12,816 routing answers and reused 3,204 answers worth $2.69 from earlier runs.
Across all 15 configurations the recorded routing cost was $15.97, or $18.95 including card writing. The table
counts reused answers only where they were first purchased.

- `--people` takes `test`, `reserve`, `development`, `all` or single names. `--experiment A C` runs only those experiments, and
  `--tries` sets how often each question is asked (3 by default, which is also the most).
- `--list LRU LRU+BM25` compares the short lists with every name, for `--experiment A C` or for D. In C it covers only the "send
  it" check, and starts every list from the workers that existed when the draft was made. Without it, that check uses one fixed
  list, which gives the same 97% and 96%.
- `--list` takes one or more [combinations](#every-combination), such as `--list names+check names+check+cards`.
  Lists with `+cards` require the `cards` command first. D takes them only in the long chat, so `--list all` doesn't work in the
  short one.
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
