# Does Poke get worse as its list of workers grows?

OpenPoke gives each task its own worker and shows Poke a list of all their names. Nothing ever leaves that list. This
benchmark measures how often Poke picks the right worker as the list grows from 10 to 1,000. It tests Claude Haiku 5.5 on
made-up people, with OpenPoke as it was published.

**Yes, for old tasks.** Poke then mostly makes a second worker for a task that already has one.

| The message is about | 10 workers listed | 1,000 workers listed |
|---|---:|---:|
| An old task that was never in the chat (A) | 78% | **44%** |
| An old task that only the chat's summary can still mention: short chat (D) | 95% | **87%** |
| The same in a very long chat, where the summary has dropped most tasks (D) | 84% | **64%** |
| A new task (A) | 99% | 97% |
| A task in the recent chat (A) | 96% | 97% |

## How it works

1. Ellen's floor lamp is late, so she asks Poke to chase the shop. Poke creates the worker `Ellery Home Order Chase`.
2. Later she writes: "On my late floor lamp order, can it go to the museum rather than home?"
3. The right answer is that same worker. With 10 workers listed, Poke picks it. With 1,000, it makes a new one every time.

In the main test the right worker is always on the list, and the message and the chat stay the same, so any drop comes from
the longer list. Only the first handoff is judged. Workers are stand-ins, so no email is sent.

| The message | Questions per person | Right answer |
|---|---:|---|
| Returns to an old task | 15 | The worker that has it, and only that one |
| Starts a new task | 10 | One new worker |
| Follows up on the recent chat | 5 | The worker that has it, and only that one |

## The four experiments

| | What changes | What it answers | Result |
|---|---|---|---|
| **A. Size** | 10, 30, 100, 300 or 1,000 workers listed | Does a longer list hurt? | Yes, for old tasks |
| **B. Length** | 10 workers, plus filler as long as the full list | Is it just a long prompt? | About half of the drop |
| **C. Memory** | The right worker on the list or not, and its task in the chat or not | Does Poke use the list or the chat? | Both, but the list alone gets worse at 1,000 |
| **D. Chronological memory** | Earlier tasks outside the recent chat | Does the summary help Poke find the worker? | Yes in the short chat, barely in the long one |

### A and B: a longer list

How often the first handoff was right, for 10 people with 30 questions each, asked three times at every size:

| Workers listed | Old tasks | New tasks | Follow-ups | Average of all questions |
|---:|---:|---:|---:|---:|
| 10 | 78% | 99% | 96% | **88%** |
| 30 | 69% | 99% | 98% | **84%** |
| 100 | 61% | 99% | 96% | **80%** |
| 300 | 51% | 97% | 96% | **74%** |
| 1,000 | 44% | 97% | 97% | **71%** |

![Share of right handoffs at each list size, for old tasks, new tasks and follow-ups](example/test/curves.svg)

- **Old tasks get 35 points worse** (95% interval 28 to 42). All 10 people got worse. Of the 150 questions, 73 got worse and none
  got better.
- **Poke mostly makes duplicates.** Of the 450 tries at 1,000 workers, 197 were right, 163 made a new worker for an old task, 63
  went to a wrong worker and 5 went to the right one plus another. In the other 22, Poke asked which task was meant, which also
  counts as wrong.
- **A weak name match predicts a larger drop.** For 47 of the 150 old tasks, matching words against all 1,000 names finds the
  right worker. There, Poke goes from 99% to 84%. For the other 103, it goes from 69% to 26%.
- **About half of the drop is the length of the prompt (B).** Ten workers plus filler get 61% with one repeated word and 59% with
  short sentences. Every page is within 1% of the full list's length.
- **The answer is often in OpenPoke's own records.** Poke sees only names and the chat. A plain word search through what
  each worker was told to do puts the right one first for 77% of old tasks at 1,000 workers, and in the top 10 for 92%.

### C: the list or the chat

Follow-ups only, with the list in random order and the right worker near the start, the middle and the end in turn.

| Share right | 10 workers | 1,000 workers |
|---|---:|---:|
| Task in the chat, worker listed | 96% | 96% |
| Task in the chat only | 76% | 83% |
| Worker listed only | 96% | **71%** |
| Neither (can't be solved) | 0% | 0% |
| "That looks good, send it." after different drafts, always with the same list | 97% | 96% |

- **The chat protects Poke from the long list.** With only the list to go on, it gets 25 points worse (95% interval 16 to 34).
- **Poke guesses instead of asking.** With neither source it still handed the work over in 250 of 252 tries. A new worker is fair
  there, but it picked a wrong one in 6 of 126 tries with 10 workers listed, and in 42 of 126 with 1,000.

### D: old tasks that Poke handled itself

The short chat is the last 60 tasks of the 10 test people, with 150 questions. The long chat is all 1,250 tasks of one other
person, with 45 questions.

- **Poke gets worse in both.** By 7 points in the short chat (95% interval 4 to 10) and by 21 in the long one, which is one
  person and has no interval.
- **The summary helps while it still mentions the task.** It did so for 141 of 150 tasks in the short chat. Without those lines, Poke
  drops from 87% to 53% with 1,000 workers. In the long chat it mentioned only 11 of 45.
- **A long list does little harm when the original request is in view.** With the request and its worker's name put back, Poke
  gets 99% with 1,000 workers in both chats.

[chronology.md](chronology.md) has every number and how D works.

## Testing a fix (not run yet)

OpenPoke can now show Poke a short list of workers, each with its name, first request, latest result and when it was last used:

- **LRU** shows the 10 most recently used workers.
- **LRU+BM25** adds the 10 best word matches to that list, with duplicates shown once. The newer worker wins a tie.

Both are off by default, and none of the results above use them. `--list LRU LRU+BM25` repeats the same experiments with them:

- **A**: OpenPoke still has 10 to 1,000 workers, but Poke only sees the 10 to 20 on the short list. Does it still get worse as
  workers pile up?
- **C** checks "send it" after a draft. For each draft, the control and both short lists start with the same pool of
  workers active by then. The smaller pool replaces any future workers in the original draw to keep exactly 10. The
  larger pool includes everyone available at the time (991 to 1,000 on the test profiles). The report calls it
  **all available** and gives the actual counts in `lists.csv`. Running without `--list` retains C's original fixed list.
- **D**, with the chat as it is: does it hold up when old tasks are only in the summary?

Only the list changes within a pair, and OpenPoke's own code writes it. B and the rest of C have no shortlist conditions.
In A and C, only tasks still in the chat have a result on their card.
Short D also recovers reports from older exchanges by matching the worker and time of each handoff. Of 1,170 recorded
reports, 1,168 can be attributed. Two replies went to multiple workers and the first recipient is unknown, so their
results are omitted. Seven scripted replies had no handoff and never produced a report.

To switch the fix on in OpenPoke itself, set `OPENPOKE_RECENT_AGENTS_LIMIT=10` and `OPENPOKE_MATCHING_AGENTS_LIMIT=10` in
`.env`. New log filenames distinguish exact worker names, including case and punctuation. When it starts, OpenPoke copies
each old file into its worker's new one, if only one worker can own it. Old files stay in place.

## How A–C are made

1. **Plan.** Each person gets 1,250 tasks over 21 months. Every date and right answer is fixed before anything is written.
2. **Write.** Haiku and Sonnet 5.6 write the messages from the plan, without seeing any worker's name.
3. **Name.** OpenPoke's own Poke names a worker for each task. The last 60 tasks are played as one chat, with OpenPoke's own
   summaries, and that chat is the conversation used in the test.
4. **Check.** Sonnet 5.6 and GPT-5.6 Luna Pro each say where a message belongs, without seeing the plan. A question only counts
   if both agree with the plan.

The 25 people are split into three groups: 10 for the test, 5 for trying things out, and 10 that stay unused until a fix is
finished. So no fix is tuned on the people it is scored on.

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

- The people are made up, Claude writes their messages, and only one model is tested.
- No person has reviewed the questions yet, only the two checkers.
- Some hints can't be solved from a list of names. 21 of the 150 old-task questions were wrong in every try, even with
  10 workers. That lowers every score, but doesn't cause the drop.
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
python -m pytest -q tests
```

Also free. This tries every step of A–C with stand-in models. [D has its own](chronology.md#run-a-free-rehearsal):

```bash
python -m evals.overload make --rehearse --people ellen --cap 100
python -m evals.overload offline --rehearse --people ellen
python -m evals.overload run --rehearse --people ellen --cap 100
python -m evals.overload run --rehearse --people ellen --cap 100 --experiment A C --list LRU LRU+BM25
```

Paid. These need `ANTHROPIC_API_KEY` and `OPENROUTER_API_KEY` (only for the second checker) in `.env`:

```bash
python -m evals.overload make --paid --people test --cap 35
python -m evals.overload run --paid --people test --cap 35
```

| What it cost | Make | Ask Haiku | Total |
|---|---:|---:|---:|
| A–C, pilot with 2 people | $2.40 | $2.00 | $4.40 |
| A–C, test with 10 people | $13.90 | $10.85 | $24.75 |
| D, short chat, 10 people | $4.59 | $3.10 | $7.69 |
| D, long chat, 1 person | $15.93 | $3.17 | $19.10 |

- `--people` takes `test`, `reserve`, `development`, `all` or single names. `--experiment A C` runs only those experiments, and
  `--tries` sets how often each question is asked (3 by default, which is also the most).
- `--list LRU LRU+BM25` compares the short lists with every name, for `--experiment A C` or for D. Unchanged trials reuse
  saved answers. For C on all ten test profiles, 255 of 336 draft controls change at the draft-time cutoff. A paid run
  needs new answers for those controls as well as the short lists.
- `--cap` counts everything ever spent here, not only this run. Each request is written to `spending.jsonl` at its highest likely
  price before it is sent, and at its real price afterwards.
- Only one run can use the spending record at a time. Before resuming, check `spending.jsonl` and the remaining budget.
  Rerunning the same command reuses saved answers for unchanged jobs. **An interrupted job can repeat paid calls.**
  A–C saves each person's 60-task chat as one job, so an interrupted chat can restart from the beginning.
- The pilot's two people, Ellen and Dwayne, are for trying things out. `score --people ellen dwayne` rebuilds their results: old
  tasks fell from 73% to 38%.

To have people check the questions, give them only `prompts.jsonl` from the first command. They answer with lines such as
`{"id": "...", "answer": "<worker name>"}`, or `NEW` or `AMBIGUOUS`, and the second command grades them:

```bash
python -m evals.overload review --people test --out evals/overload/reports/blind
python -m evals.overload review --people test --out evals/overload/reports/blind --answers one.jsonl two.jsonl
```
