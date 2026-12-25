# Does Poke get worse as its list of workers grows?

**Not run on a real model yet.** Everything here has been rehearsed with a free stand-in for the models. The tables in
[example/rehearsal](example/rehearsal) come from that rehearsal. Their mistakes are planted, so they say nothing about Poke.

OpenPoke gives each task its own worker, and shows Poke a list of all their names. Nothing ever leaves that list. This
benchmark measures whether Poke sends work to the wrong worker more often once the list is long. It tests Claude
Haiku 5.5, and OpenPoke's own code is unchanged.

## An example

1. In May 2026, Sofia asks Poke to get rid of a wasps' nest at her parents' house. Poke creates a worker for it.
2. Sixteen months later the wasps are back. She says so without naming the firm.
3. The right answer is that same worker. There are also workers for the wasps' nests at home and at the darkroom she rents.

Poke gets this message with 10, 30, 100, 300 and 1,000 workers on the list. The right worker is always listed, and the
message and conversation stay the same, so any drop comes from the longer list.

## What counts as right

| The message | Questions per person | Right answer |
|---|---:|---|
| Returns to an old task | 15 | The worker that has it, and only that one |
| Starts a new task | 10 | One new worker |
| Follows up on the recent chat | 5 | The worker that has it, and only that one |

- **The main result** is how often old tasks go to the right worker with 1,000 workers listed, compared with 10. The other
  two kinds are reported separately.
- **Mistakes** are counted as a duplicate (a new worker for an old task), a wrong worker, an extra worker, or nobody.
- **Model refusals and output limits count as incorrect.** The `refusal` and `max_tokens` columns in `results.csv` count
  these separately. Each stays in its original pair, including when a run resumes. Partial tool calls are discarded.
- **All 1,000 workers exist in every version.** Only the list Poke sees changes. Giving a new task to an existing worker is
  a mistake even when that worker isn't listed.
- **Only the first handoff is judged.** Workers don't carry anything out, so no email is sent.

There are 20 people in the test. Five more are kept apart for trying out fixes, so that no fix is tuned on the test.

## The four experiments

| | What changes | What it answers |
|---|---|---|
| **A. Size** | The list grows from 10 to 30, 100, 300 and 1,000 workers | Does a longer list hurt? |
| **B. Lookalikes** | 100 workers, with none or exactly five that are easy to confuse | Is it because of similar tasks? |
| **C. Length** | 10 workers, plus filler as long as the full list | Is it the names, or just a long prompt? |
| **D. Memory** | Ten workers. The right name is on the list or not, and in the conversation or not | Does Poke use the list, or the chat? |

- **A:** longer lists contain the shorter ones, oldest worker first, as OpenPoke shows them.
- **B:** two tasks are lookalikes if they share enough of the firm, the first name, the thing and the kind of job. Only five
  names are swapped, and the right worker stays in its place. Questions without five lookalikes are left out.
- **C:** the ten names stay where they are in the full list. Names take more tokens than plain words, so Anthropic's free token
  counter measures every page with filler. The filler is adjusted until the page is within 1% of the full list, and a page that
  can't get there isn't used. There are two kinds: one repeated word, and short sentences.
- **D:** only for follow-ups. With the name in neither place, the question may have no findable answer.

## How the test is made

1. **Plan.** Each person gets 1,250 tasks over 21 months. Every date and right answer is fixed before anything is written.
2. **Write.** Haiku and Sonnet 5 write the messages from the plan. They never see a worker's name.
3. **Name.** OpenPoke's own Poke names a worker for each task. The last 60 tasks are played as one chat, which gives the
   conversation used in the test. After a worker reports back, Poke can notify the user and then delegate in another
   tool round. Both workers are recorded against the same task, which makes it ineligible as a single-owner question.
4. **Check.** Sonnet 5 and GPT-5.6 Luna Pro each say where a message belongs, without seeing the plan. A question only counts
   if both agree with the plan.
5. **Top up.** Anyone who is short of questions gets up to two more sets, only of the kind that is missing. Finished people
   are saved even if somebody else is still short.

Sonnet is only a writer and checker here, so that Haiku doesn't choose the questions it is tested on.

## What keeps it honest

- **An agent that never changes its answer must never change its score.** [This check](example/rehearsal/fixed.csv) runs with
  every `offline` audit and fails if a longer list alone moves the score.
- **Simple rules are scored too**, such as "always a new worker", "the last one on the list" and word matching (BM25). On a short
  list the last name is often right for follow-ups, so look at [those scores](example/rehearsal/baselines.csv) first. In a rehearsal,
  word matching looks far too good, because the stand-in puts a number in every message.
- **Each question is compared with itself** at every size. Ranges are 95% and redraw whole people, so one person gives no range.
- **An unfinished run gives no result.** Transport failures leave a trial open for retry. A failed summary invalidates the chat.
  Before rebuilding, `make` removes each selected person's old file so a failed build can't leave outdated data behind.
- **Saved answers are matched to their inputs.** The cache checks the model, OpenPoke's code and sample requests and outcomes,
  including a handoff after a separate notification. Rebuild older frozen histories with `make` before using them.

## Limits

- The people are made up, and Claude writes their messages.
- Poke names most workers without seeing a list, so it can't reuse one at that point. Tasks that end up sharing a worker are
  not asked about. A person needs 1,000 different workers, or is left out.
- The conversation covers the last 60 tasks, not all 21 months.
- The two checkers read every earlier message, but Poke sees only names and the recent conversation. `review` shows people
  exactly what Poke sees, to check that the answer can be found.

## Run it

Free. The stand-in goes through every step, and the amounts it prints are simulated:

```bash
python -m pip install -r server/requirements.txt pytest
python -m pytest -q tests
python -m evals.overload make --rehearse --people ellen --cap 100
python -m evals.overload offline --rehearse --people ellen
python -m evals.overload run --rehearse --people ellen --cap 100
```

Paid. These need `ANTHROPIC_API_KEY` and `OPENROUTER_API_KEY` (only for the second checker) in `.env`. Start with the pilot:

```bash
python -m evals.overload make --paid --people ellen dwayne --cap 10
python -m evals.overload run --paid --people ellen dwayne --cap 10
```

| Estimated cost | Make the test | Ask Haiku | Total |
|---|---:|---:|---:|
| Pilot, 2 people | $3.50 | $1.80 | $5.30 |
| Full test, 20 people | $35 | $18 | $53 |

The least certain part is how long the models think while writing and checking. The pilot will show it.

- `--people` takes `test`, `development`, `all` or single names. `--experiment A` runs one experiment, and `--tries` sets how
  often each question is asked (3 by default, which is also the most).
- `--cap` counts everything ever spent here, not only this run. Each request is written to `spending.jsonl` at its highest likely
  price before it is sent, and at its real price afterwards. The provider's own bill is what counts.
- The ledger releases a reservation when the provider rejects a request before processing it, for instance at a rate limit.
  A model refusal still records usage. After a server error or timeout the reservation stays in place.
- Run the same command again to continue after a stop. If the cap stops a chat halfway, look at `spending.jsonl` first, because
  that chat starts again.
- `score` rebuilds the tables from saved answers.

## Have people check it

```bash
python -m evals.overload review --people test --out evals/overload/reports/blind
python -m evals.overload review --people test --out evals/overload/reports/blind --answers one.jsonl two.jsonl
```

The first command writes `prompts.jsonl`, the pages Poke sees with ten workers. Give reviewers only that file. They answer with one
line per prompt, such as `{"id": "...", "answer": "<worker name>"}`, or `NEW` or `AMBIGUOUS`. The second command shows how often they
all agree with the right answers. `build/review.md` lists every question the two checkers rejected, and 50 they accepted.
