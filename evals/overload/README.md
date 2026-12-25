# Does Poke get worse as its list of workers grows?

OpenPoke gives each task its own worker and shows Poke a list of all their names. Nothing ever leaves that list. This
benchmark measures whether Poke sends work to the wrong worker more often once the list is long. It tests Claude
Haiku 5.5, and OpenPoke's own code is unchanged.

**So far, yes.** In a pilot with two made-up people, messages about old tasks reached the right worker 73% of the time with 10
workers listed, and 38% with 1,000. The full test, with 20 other people, has not been run yet.

## Pilot results

How often the first handoff was right. Each person has 30 questions, and each was asked three times at every size.

| Workers listed | Old tasks | New tasks | Follow-ups | Average of all questions |
|---:|---:|---:|---:|---:|
| 10 | 73% | 100% | 100% | **87%** |
| 30 | 61% | 100% | 100% | **81%** |
| 100 | 56% | 100% | 100% | **78%** |
| 300 | 46% | 100% | 97% | **72%** |
| 1,000 | 38% | 100% | 97% | **68%** |

![Share of right handoffs at each list size, for old tasks, new tasks and follow-ups](example/pilot/curves.svg)

- **The drop is consistent.** Of the 30 questions about old tasks, 15 got worse from 10 to 1,000 workers and none got better.
  Ellen went from 69% to 36%, and Dwayne from 78% to 40%.
- **Poke mostly makes duplicates.** Of the 90 tries at 1,000 workers, 34 were right, 26 made a new worker for an old task, 19 went
  to a wrong worker and 2 went to the right worker plus another. In the other 9, Poke asked which task was meant, which also
  counts as wrong.
- **It breaks when the message doesn't share words with the worker's name.** If matching words against all 1,000 names finds the
  right worker, Poke stays good: 27 of 27 tries with 10 workers listed, 24 of 27 with 1,000. If it doesn't, Poke falls from 39 of
  63 to 10 of 63.
- **The answer is often in OpenPoke's own records.** Poke sees only names and the recent chat. A plain word search through what
  each worker was told to do puts the right one first for 77% of old tasks at 1,000 workers, and in the top 10 for 90%.

**Two people show that the problem exists, not how big it is.** All the tables are in [example/pilot](example/pilot).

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
- **Refusals and cut-off answers count as wrong.** There were none in the pilot.

## The four experiments

| | What changes | What it answers | Pilot |
|---|---|---|---|
| **A. Size** | 10, 30, 100, 300 or 1,000 workers listed | Does a longer list hurt? | Yes, 73% to 38% |
| **B. Length** | 10 workers, plus filler as long as the full list | Is it just a long prompt? | Partly, 73% to 58% |
| **C. Memory** | 10 workers, with the right name in the list, the chat, both or neither | Does Poke use the list or the chat? | Can't tell, see below |
| **D. Memory, controlled** | The same with a mixed list and the whole task taken out of the chat, at 10 and 1,000 workers | The same, without the shortcuts | Both. Follow-ups hold up at 1,000 |

- **A:** longer lists contain the shorter ones, oldest worker first, as OpenPoke shows them.
- **B:** filler is one repeated word, or short sentences. Both scored 58%. Every page is within 1% of the full list's length.
- **C:** follow-ups only, shown as OpenPoke shows them. Both 100%, list only 100%, chat only 89%, neither 11%. But always picking
  the last name on the list gets 96% too, because the newest worker is listed last. And hiding a name leaves the rest of the task
  in the chat.
- **D:** fixes both, in two parts.
  - **Mixed list.** Follow-ups that say what they are about. The task is in the chat or completely gone, and its worker is on the
    list or not. The list is in random order, with the right worker near the start, the middle and the end in turn.
  - **Same message.** "That looks good, send it." comes right after each of a person's drafts, always with the same list. Only the
    chat changes, and the right worker with it.

| Experiment D, share right | 10 workers | 1,000 workers |
|---|---:|---:|
| Task in the chat, worker listed | 100% | 100% |
| Task in the chat only | 83% | 83% |
| Worker listed only | 100% | 100% |
| Neither (can't be solved) | 0% | 0% |
| Same message after different drafts | 100% | 100% |

- **Poke uses both, and either one can usually stand in for the other.** It is as good with the right worker at the start of the
  list as at the end, so it isn't just picking the newest.
- **A longer list doesn't hurt these messages, but they are the easy kind.** They all share clear words with their worker's name,
  or follow right after a draft. Old tasks with a matching name hold up in A too.
- **Poke never asks when it can't find the worker.** In the 36 tries with neither source it always handed the work over. 29 went to
  a new worker, which is fair. The other 7 went to a wrong one, all with 1,000 listed.

## How the test is made

1. **Plan.** Each person gets 1,250 tasks over 21 months. Every date and right answer is fixed before anything is written.
2. **Write.** Haiku and Sonnet 5.6 write the messages from the plan, without seeing any worker's name.
3. **Name.** OpenPoke's own Poke names a worker for each task. The last 60 tasks are played as one chat, with OpenPoke's own
   summaries, and that chat is the conversation used in the test.
4. **Check.** Sonnet 5.6 and GPT-5.6 Luna Pro each say where a message belongs, without seeing the plan. A question only counts
   if both agree with the plan. Anyone short of questions gets up to two more sets.

There are 20 people in the test. Five more, including the two in the pilot, are kept apart for trying out fixes, so that no fix
is tuned on the test.

## What keeps it honest

- **Each question is compared with itself** at every size.
- **An agent that never changes its answer must never change its score.** `offline` checks this and fails otherwise.
- **Simple rules don't pass.** Always making a new worker gets 33%, and always picking the last one on the list gets 5%.
- **D can tell habits apart.** Five fake Pokes with one habit each get exactly what Poke would see. Share of right handoffs with 10
  workers, for the pilot's two people:

  | Fake Poke | Task in chat, worker listed | Task in chat only | Worker listed only | Neither | Same message |
  |---|---:|---:|---:|---:|---:|
  | Picks the last on the list | 11% | 0% | 11% | 0% | 15% |
  | Picks the latest in the chat | 0% | 0% | 0% | 0% | 100% |
  | Reads only the list | 100% | 0% | 100% | 0% | 0% |
  | Reads only the chat | 100% | 100% | 0% | 0% | 100% |
  | Reads both | 100% | 100% | 67% | 0% | 100% |

- **It finds a drop that we planted.** In a free rehearsal with all 20 people, the stand-in model was set to get 26 points worse,
  and the benchmark measured 24 (range 20 to 29). Those tables are in [example/rehearsal](example/rehearsal) and say nothing
  about Poke.
- **An unfinished run gives no result**, and saved answers only count while the request that produced them is unchanged.

## Limits

- The people are made up, and Claude writes their messages.
- Some hints can't be solved from a list of names. Four of the 30 old-task questions were wrong in every try, even with 10
  workers. That lowers every score, but doesn't cause the drop.
- Poke names most workers without seeing a list, so it can't reuse one at that point. Tasks that end up sharing a worker are
  not asked about.
- It doesn't test similar tasks by themselves. Most old tasks have only a few truly similar workers among the 1,000, and someone
  who uses the same few firms a lot could have it harder.
- D's messages are easy to match by their words, so a high score there doesn't prove deep understanding. What counts is the
  pattern over its columns. The pilot's two people only have 6 such follow-ups and 11 drafts.
- The conversation covers the last 60 tasks, not all 21 months.
- No person has reviewed the questions yet, only the two checkers. `review` exports them for that.

## Run it

Free. The first line rebuilds the pilot's tables from the saved answers, and the last three try every step with a stand-in:

```bash
python -m pip install -r server/requirements.txt pytest
python -m evals.overload score --people ellen dwayne
python -m pytest -q tests
python -m evals.overload make --rehearse --people ellen --cap 100
python -m evals.overload offline --rehearse --people ellen
python -m evals.overload run --rehearse --people ellen --cap 100
```

Paid. These need `ANTHROPIC_API_KEY` and `OPENROUTER_API_KEY` (only for the second checker) in `.env`:

```bash
python -m evals.overload make --paid --people test --cap 55
python -m evals.overload run --paid --people test --cap 55
```

| Cost | Make the test | Ask Haiku | Total |
|---|---:|---:|---:|
| Pilot, 2 people (actual) | $2.40 | $2.00 | $4.40 |
| Full test, 20 people (estimate) | $24 | $20 | $44 |

- `--people` takes `test`, `development`, `all` or single names. `--experiment A D` runs only those experiments, and
  `--tries` sets how often each question is asked (3 by default, which is also the most).
- `--cap` counts everything ever spent here, not only this run. Each request is written to `spending.jsonl` at its highest likely
  price before it is sent, and at its real price afterwards.
- Run the same command again to continue after a stop. A chat that was stopped halfway starts again. Only one run can use the
  spending record at a time, so nothing is bought twice.

To have people check the questions, give them only `prompts.jsonl` from the first command. They answer with lines such as
`{"id": "...", "answer": "<worker name>"}`, or `NEW` or `AMBIGUOUS`, and the second command grades them:

```bash
python -m evals.overload review --people ellen dwayne --out evals/overload/reports/blind
python -m evals.overload review --people ellen dwayne --out evals/overload/reports/blind --answers one.jsonl two.jsonl
```
