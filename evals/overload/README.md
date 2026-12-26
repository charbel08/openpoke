# Does Poke get worse as its list of workers grows?

OpenPoke gives each task its own worker and shows Poke a list of all their names. Nothing ever leaves that list. This
benchmark measures whether Poke sends work to the wrong worker more often once the list is long. It tests Claude
Haiku 5.5, and OpenPoke's own code is unchanged.

**Yes.** With 10 made-up people, messages about old tasks reached the right worker 78% of the time with 10 workers listed, and
44% with 1,000. That is 35 points worse (95% interval 28 to 42), and all 10 people got worse.

**It depends on what Poke still remembers.** In that test the chat held only the last 60 tasks, so the old ones were never in it.
Experiment D asks about tasks that Poke handled earlier in the same chat. While its summary still mentioned most of them, it went
from 95% to 87%. After 1,250 tasks the summary had dropped most of them, and it went from 84% to 64%. With the original request
and the worker's name put back, it got 99% with 1,000 workers in both.

## Results for A

How often the first handoff was right. Each person has 30 questions, and each was asked three times at every size.

| Workers listed | Old tasks | New tasks | Follow-ups | Average of all questions |
|---:|---:|---:|---:|---:|
| 10 | 78% | 99% | 96% | **88%** |
| 30 | 69% | 99% | 98% | **84%** |
| 100 | 61% | 99% | 96% | **80%** |
| 300 | 51% | 97% | 96% | **74%** |
| 1,000 | 44% | 97% | 97% | **71%** |

![Share of right handoffs at each list size, for old tasks, new tasks and follow-ups](example/test/curves.svg)

- **The drop is consistent.** Of the 150 questions about old tasks, 73 got worse from 10 to 1,000 workers and none got better.
- **Poke mostly makes duplicates.** Of the 450 tries at 1,000 workers, 197 were right, 163 made a new worker for an old task, 63
  went to a wrong worker and 5 went to the right worker plus another. In the other 22, Poke asked which task was meant, which
  also counts as wrong.
- **A weak name match predicts a larger drop.** For 47 of the 150 old tasks, matching words against
  all 1,000 names finds the right worker. There, Poke goes from 99% to 84%. For the other 103, it goes from 69% to 26%.
- **About half of the drop is the length of the prompt.** Ten workers plus filler as long as the full list get 59% to 61%.
- **Follow-ups hold up only because the recent chat still shows them.** Take the task out of the chat, and they fall from 96% to
  71% as well (experiment C).
- **The answer is often in OpenPoke's own records.** Poke sees only names and the recent chat. A plain word search through what
  each worker was told to do puts the right one first for 77% of old tasks at 1,000 workers, and in the top 10 for 92%.

All the tables are in [example/test](example/test). An earlier pilot with two other people, Ellen and Dwayne, showed the same: old
tasks fell from 73% to 38%. Its tables are in [example/pilot](example/pilot).

## Results for D

Here Poke handled every task itself, but the recent chat no longer shows it. All that can be left is a line in OpenPoke's summary.

| What Poke sees | Short chat, 10 workers | Short chat, 1,000 | Long chat, 10 workers | Long chat, 1,000 |
|---|---:|---:|---:|---:|
| The chat as it is | 95% | 87% | 84% | **64%** |
| The task cut from the summary | 80% | 53% | 82% | 61% |
| The original request and its worker's name added | 99% | 99% | 100% | **99%** |
| The original messages put back | not run | not run | 99% | 96% |

The short chat is the last 60 tasks of the 10 test people, with 150 questions. The long chat is all 1,250 tasks of one other
person, with 45 questions. OpenPoke rewrote its summary about 4 times in the first and 94 times in the second.

- **Poke gets worse in both.** By 7 points in the short chat (95% interval 4 to 10) and by 21 in the long one. That is one
  person, so there is no interval, but it fell at every step: 84%, 79%, 76%, 71% and 64%.
- **The summary helps while it still mentions the task.** In the short chat it did for 141 of 150 tasks. Without those lines, Poke
  drops from 87% to 53% with 1,000 workers.
- **In a long chat it forgets.** It mentioned only 11 of the 45 tasks. In neither chat did it clearly say which worker had a task.
- **In the long chat, Poke makes duplicates.** With 1,000 workers, 49 of 135 tries were wrong. In 44, Poke made a new worker for a
  task that already had one. In the other 5 it used nobody.
- **A long list does little harm when the original request is in view.** Poke then loses 0 to 3 points from 10 to 1,000 workers.

[chronology.md](chronology.md) has every list size and how D works. The tables are in [example/d-short](example/d-short) and
[example/d-long](example/d-long).

## An example

1. Ellen's floor lamp is late, so she asks Poke to chase the shop. Poke creates the worker `Ellery Home Order Chase`.
2. Later she writes: "On my late floor lamp order, can it go to the museum rather than home?"
3. The right answer is that same worker. With 10 workers listed, Poke picks it. With 1,000, it makes a new one every time.

The right worker is always on the list, and the message and conversation stay the same, so any drop comes from the longer list.

## What counts as right

| The message | Questions per person | Right answer |
|---|---:|---|
| Returns to an old task | 15 | The worker that has it, and only that one |
| Starts a new task | 10 | One new worker |
| Follows up on the recent chat | 5 | The worker that has it, and only that one |

- **The main result** is old tasks with 1,000 workers listed, compared with 10.
- **Only the first handoff is judged.** Workers don't carry anything out, so no email is sent.
- **Refusals and cut-off answers count as wrong.** There were none.

## The four experiments

| | What changes | What it answers | Result |
|---|---|---|---|
| **A. Size** | 10, 30, 100, 300 or 1,000 workers listed | Does a longer list hurt? | Yes, 78% to 44% |
| **B. Length** | 10 workers, plus filler as long as the full list | Is it just a long prompt? | About half, 78% to 60% |
| **C. Memory** | The right worker on the list or not, and its task in the chat or not, at 10 and 1,000 workers | Does Poke use the list or the chat? | Both, but the list alone gets worse at 1,000 |
| **[D. Chronological memory](chronology.md)** | Tasks that Poke handled and now sees only in its summary, with and without that memory. A short chat for 10 people, a long one for 1 | Does the summary protect old tasks? | Yes, until it forgets them |

- **A:** longer lists contain the shorter ones, oldest worker first, as OpenPoke shows them.
- **B:** filler is one repeated word (61%), or short sentences (59%). Every page is within 1% of the full list's length.
- **C:** follow-ups only, in two parts.
  - **Mixed list.** Follow-ups that say what they are about. The task is in the chat or completely gone, and its worker is on the
    list or not. The list is in random order, with the right worker near the start, the middle and the end in turn.
  - **Same message.** "That looks good, send it." comes right after each of a person's drafts, always with the same list. Only the
    chat changes, and the right worker with it.
- **C replaced a simpler version** that couldn't answer its question. It kept the newest worker last on the list, so always picking
  the last name already got 98%. It also hid only the worker's name in the chat, not the rest of the task. Its answers are still in
  [results/haiku.jsonl](results/haiku.jsonl), but nothing uses them.

| Experiment C, share right | 10 workers | 1,000 workers |
|---|---:|---:|
| Task in the chat, worker listed | 96% | 96% |
| Task in the chat only | 76% | 83% |
| Worker listed only | 96% | **71%** |
| Neither (can't be solved) | 0% | 0% |
| Same message after different drafts | 97% | 96% |

- **The chat protects Poke from the long list.** With the task in the chat, 1,000 workers do no harm. With only the list to go on,
  Poke gets 25 points worse (95% interval 16 to 34).
- **It doesn't just pick the newest worker.** With both sources it is as good with the right worker at the start of the list as at
  the end.
- **Poke guesses instead of asking.** With neither source it handed the work over in 250 of 252 tries. A new worker is fair there,
  but a wrong one isn't: that happened in 6 of 126 tries with 10 workers listed, and in 42 of 126 with 1,000.

## How A–C are made

1. **Plan.** Each person gets 1,250 tasks over 21 months. Every date and right answer is fixed before anything is written.
2. **Write.** Haiku and Sonnet 5.6 write the messages from the plan, without seeing any worker's name.
3. **Name.** OpenPoke's own Poke names a worker for each task. The last 60 tasks are played as one chat, with OpenPoke's own
   summaries, and that chat is the conversation used in the test.
4. **Check.** Sonnet 5.6 and GPT-5.6 Luna Pro each say where a message belongs, without seeing the plan. A question only counts
   if both agree with the plan. Anyone short of questions gets up to two more sets.

There are 10 people in the test. Five others, including the two in the pilot, are for trying out fixes, so that no fix is tuned on
the test. The last 10 stay unused until a fix is finished, to try it on people nobody has looked at.

## What keeps it honest

- **Each question is compared with itself** at every size.
- **An agent that never changes its answer must never change its score.** `offline` checks this and fails otherwise.
- **Simple rules don't pass.** With 1,000 workers, always making a new one gets 33%, and always picking the last one on the list
  gets 3%.
- **C can tell habits apart.** Five fake Pokes with one simple habit each get exactly what Poke would see. Share of right handoffs
  with 10 workers:

  | Fake Poke | Task in chat, worker listed | Task in chat only | Worker listed only | Neither | Same message |
  |---|---:|---:|---:|---:|---:|
  | Picks the last on the list | 7% | 0% | 7% | 0% | 10% |
  | Picks the latest in the chat | 0% | 0% | 0% | 0% | 100% |
  | Reads only the list | 81% | 0% | 81% | 0% | 0% |
  | Reads only the chat | 93% | 93% | 0% | 0% | 100% |
  | Reads both | 79% | 79% | 12% | 0% | 100% |

  The fakes only match words, so they miss some messages. What counts is where each one drops to 0%, or close to it for the last
  one, which falls for a wrong worker in the chat that shares a common word.

- **It finds a drop that we planted.** In a free rehearsal with 20 people, the stand-in model was set to get 26 points worse,
  and the benchmark measured 24 (range 20 to 29). Those tables are in [example/rehearsal](example/rehearsal) and say nothing
  about Poke.
- **An unfinished run gives no result**, and saved answers only count while the request that produced them is unchanged.

## Limits

- The people are made up, and Claude writes their messages.
- Some hints can't be solved from a list of names. 21 of the 150 old-task questions were wrong in every try, even with
  10 workers. That lowers every score, but doesn't cause the drop.
- Poke names most workers without seeing a list, so it can't reuse one at that point. Tasks that end up sharing a worker are
  not asked about.
- It doesn't test similar tasks by themselves. Most old tasks have only a few truly similar workers among the 1,000, and someone
  who uses the same few firms a lot could have it harder.
- C's messages are easy to match by their words, so a high score there doesn't prove deep understanding. What counts is the
  pattern over its columns. It has 42 such follow-ups and 56 drafts.
- The pilot's two people were made slightly differently. Some of their workers booked things before the person had approved a draft,
  so Poke apologized in 5 of 48 recent reports. In the test, only tasks that contact nobody are done straight away, and every draft
  has an email address. None of the 235 recent reports led to an apology.
- A–C use the last 60 tasks as conversation history. D asks about the summarized part of those chats, and separately
  replays all 21 months for one person.
- D's long chat is one person with 45 questions. The two chats also have different people and questions, so compare 10 with 1,000
  workers inside each chat, not one chat with the other.
- Adding the original request and the worker's name nearly gives the answer away. 99% is a ceiling, not what a fix would score.
- D only asks about tasks whose worker has no other task. In the long chat, 138 of the 1,038 workers had several.
- No person has reviewed the questions yet, only the two checkers. `review` exports them for that.

## Run A–C

[D has its own commands](chronology.md#run-a-free-rehearsal), with `--experiment D` and `--chat short` or `--chat long`.

Free. The second line rebuilds the results of A–C from the saved answers, the next two those of D, and the last three try every
step of A–C with a stand-in:

```bash
python -m pip install -r server/requirements.txt pytest
python -m evals.overload score --people test
python -m evals.overload score --experiment D --chat short
python -m evals.overload score --experiment D --chat long --people ellen
python -m pytest -q tests
python -m evals.overload make --rehearse --people ellen --cap 100
python -m evals.overload offline --rehearse --people ellen
python -m evals.overload run --rehearse --people ellen --cap 100
```

Paid. These need `ANTHROPIC_API_KEY` and `OPENROUTER_API_KEY` (only for the second checker) in `.env`:

```bash
python -m evals.overload make --paid --people test --cap 35
python -m evals.overload run --paid --people test --cap 35
```

| Cost | Make the test | Ask Haiku | Total |
|---|---:|---:|---:|
| Pilot, 2 people (actual) | $2.40 | $2.00 | $4.40 |
| Full test, 10 people (actual) | $13.90 | $10.85 | $24.75 |
| D, short chat, 10 people (actual) | $4.59 | $3.10 | $7.69 |
| D, long chat, 1 person (actual) | $15.93 | $3.17 | $19.10 |

- `--people` takes `test`, `reserve`, `development`, `all` or single names. `--experiment A C` runs only those experiments, and
  `--tries` sets how often each question is asked (3 by default, which is also the most).
- `--cap` counts everything ever spent here, not only this run. Each request is written to `spending.jsonl` at its highest likely
  price before it is sent, and at its real price afterwards.
- Run the same command again to continue after a stop. A chat that was stopped halfway starts again. Only one run can use the
  spending record at a time, so nothing is bought twice.

To have people check the questions, give them only `prompts.jsonl` from the first command. They answer with lines such as
`{"id": "...", "answer": "<worker name>"}`, or `NEW` or `AMBIGUOUS`, and the second command grades them:

```bash
python -m evals.overload review --people test --out evals/overload/reports/blind
python -m evals.overload review --people test --out evals/overload/reports/blind --answers one.jsonl two.jsonl
```
