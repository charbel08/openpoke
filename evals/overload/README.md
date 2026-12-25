# Does Poke get worse as its list of workers grows?

**Not run yet.** Everything below is built and rehearsed with a free stand-in for the models. The results will go here.

## The question

Poke gives every topic its own worker, and picks from a list that shows only their names. If you once asked for a quote to
repaint the hallway, then "any news on the hallway quote?" should go to that same worker. This test shows the same message
with 10, 30, 100, 300 and 1,000 workers on the list, and counts how often Poke still gets it right.

## How the test is made

1. **Plan.** 20 made-up people, each with 1,250 topics over 21 months. The plan fixes every topic, date and right answer
   before anything is written.
2. **Write.** Claude writes the messages from the plan. No worker has a name yet, so the wording can't lean on one.
3. **Name.** OpenPoke's own Poke reads each message and names the worker. The last 60 topics are played as one real chat,
   which gives the conversation Poke sees during the test.
4. **Check.** Claude Sonnet 5 and GPT-5.6 Luna Pro each say where a message belongs, without seeing the plan. It only
   counts if both agree with the plan. `build/review.md` lists every disagreement, and 50 agreed ones, for a person to check.

Each person is asked 30 messages: 15 return to an old topic, 10 start a new one, and 5 follow up on the latest chat.

## What counts as right

| The message is about | Right answer |
|---|---|
| The same job as before, even months later | The worker that has it, and only that one |
| A new job | One new worker |
| A new job for a person or firm that already has a worker | Either, so it is left out |

Mistakes are counted as a duplicate (a new worker for an old topic), a wrong worker, an extra worker, or nobody.

## What keeps it fair

- **Only the list changes.** The message, conversation and date stay the same, and longer lists contain the shorter ones.
  The right worker is always listed.
- **Is it the names or just the length?** One version has 10 workers plus meaningless lines, as long as the full list.
- **Do lookalikes matter?** One version of 100 workers has the five most similar topics, and one has none of them.
- **Simple rules should not solve it.** Half of the new topics name nobody, and many old ones are mentioned without their
  name. `make` prints how well rules such as "always a new worker" and matching words do. This is still to be checked on
  the real messages. In a rehearsal word matching looks far too good, because the stand-in puts a number in each message.
- **Chosen before the run:** the main comparisons are 10 against 1,000, 10 against 100, and 100 against 1,000. Ranges are
  95%, and redraw whole people.
- **Five more people** are kept apart for trying out fixes, so that no fix is tuned on the test.

## Limits

- The people are made up, and Claude writes their messages.
- Poke names most workers without seeing a list, so it can't reuse one at that point. Topics that still end up sharing a
  worker are not asked about.
- The conversation covers the last 60 topics, not all 21 months. Short lists leave out some workers it mentions.
- Workers don't carry anything out. The test shows who gets the work, not how well it is done.
- The models are Haiku 5.5 and Sonnet 5. OpenPoke's default, Claude Sonnet 4, is no longer sold by Anthropic.

## Run it

```bash
python -m pip install -r server/requirements.txt pytest
python -m pytest -q tests
python -m evals.overload make --people ellen --rehearse --cap 100
python -m evals.overload run --people ellen --rehearse --cap 100
```

Those are free. A rehearsal goes through every step with the stand-in, and reports what the real run would cost. For all
20 people that is about $31 to make the test, $13 to ask Haiku and $24 to ask Sonnet.

These are paid. They need `ANTHROPIC_API_KEY` and `OPENROUTER_API_KEY` (only for the second checker) in `.env`.

```bash
python -m evals.overload make --people test --cap 50
python -m evals.overload run --people test --cap 70
python -m evals.overload run --people test --model sonnet --arms 10 100 1000 --tries 1 --cap 100
python -m evals.overload score --people test
```

`--cap` counts everything ever spent here, not only this run. Each request is written to `spending.jsonl` at the most it
could cost before it is sent, and at its real cost afterwards. Run the same command again to continue after a stop.
