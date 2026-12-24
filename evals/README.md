# Agent overload eval

OpenPoke's front agent, Poke, is shown the name of every worker (execution agent) ever created. This eval
tests whether it still picks the right one as that list grows.

It gets worse. With about 10 workers listed, unmodified OpenPoke misplaces 6% of the messages that return
to an earlier topic. With all 151 listed, it misplaces 18%.

## Results for unmodified OpenPoke

| Workers listed | Right | Misplaced | Duplicate | Wrong worker | No worker |
|---|---|---|---|---|---|
| About 10 | 88% | **6%** | 17 | 1 | 21 |
| 50 | 77% | **12%** | 34 | 5 | 33 |
| All 151 | 73% | **18%** | 52 | 7 | 26 |

The last three columns count tries, out of 324: 108 returning messages, 3 tries each. The marks are
explained [below](#the-marks).

- **The list is the cause.** Misplaced work rises by 13 points from 10 workers to all (95% interval 8 to
  17). The message and the conversation stay the same, and only the list changes. 30 messages got worse,
  2 got better and 76 stayed the same.
- **Most failures are duplicates.** "Any news on the headphones money?" belongs to `SoundBarn Double
  Charge Dispute`. With 10 workers listed, Poke chose it every time. With all of them, it created a new
  worker every time, such as `Headphones Money Check`.
- **Poor names seem to make it worse.** "Can you remind Hannah I need the Q1 numbers before the 14th?"
  belongs to `Hannah February Expenses`, which had asked for them the first time. With all workers listed,
  Poke created a new worker every time. For the 14 messages like this, where the worker is named after
  another job, 50% of tries were misplaced. For the other 94 it was 13%. We sorted them by hand after
  seeing the results, so treat this as a lead, not proof.
- **New topics showed no change.** Poke gave a new topic one new worker 26 times out of 30, both with 10
  listed and with all. That is a small sample, with one try each.

## Run it

From the root of the repo, with OpenPoke's requirements installed:

```bash
pip install pytest
python -m evals.score      # free: the results above, from the saved answers
python -m evals.shown      # free: is the right worker among those Poke is shown?
python -m pytest tests     # free: checks the eval itself
```

To test a change to OpenPoke, give it a name, such as `shortlist`:

```bash
python -m evals.shown                     # free, so start here
python -m evals.run shortlist --cap 2     # paid: needs OPENROUTER_API_KEY in .env
python -m evals.score shortlist           # free: compares it with unmodified OpenPoke
```

The paid run costs about $1.50 for unmodified OpenPoke with all workers listed, or $4.40 with
`--sizes 10 50 all`. Every AI call counts towards `--cap`, whichever part of OpenPoke makes it. A run that
stops early continues when you run it again.

## How it works

Each saved message puts OpenPoke back to the moment it was sent, with the workers and logs it needs. Both
scores run the code in `server/`, so they score whatever that code does now.

1. **Is the right worker shown?** This builds the page Poke would read and looks for the right worker's
   name. Unmodified OpenPoke scores 100% because it shows everyone. Once a change shortens the list, this
   says how often the right worker is lost.
2. **Does Poke choose it?** This sends the page to Poke and stops as soon as Poke hands over the work. It
   uses OpenPoke's own loop and tools. Only the workers are replaced, so nothing is carried out.

The right worker is always on the list. Lists of 10 and 50 are filled with random others, and each try
gets its own.

### The marks

No AI judges the answers. A mark compares worker names, letter for letter, as OpenPoke does.

| Mark | Meaning for a returning message |
|---|---|
| right | It went to a worker that had already handled the topic |
| duplicate | Poke used a name that doesn't exist, so OpenPoke creates another worker |
| wrong | It went to an existing worker that never handled the topic |
| no worker | Poke answered without giving anyone the work |
| right + extra | A right worker got it, and so did another. This happened once at each size |

*Misplaced* means duplicate or wrong. Read it together with *right*: a change could lower *misplaced* just
by making Poke hand over less work.

## The data

It comes from one long chat with unmodified OpenPoke (commit `5b5f635`, every role on Claude Haiku 5.5):
735 messages over five simulated months, with a fake inbox and made-up people. We planned the 156 topics.
Claude wrote the first message of each visit before the chat, and all 138 test messages are first
messages. An AI playing the user, Robin, wrote the follow-ups during the chat. OpenPoke created and named
the workers itself.

| File | What it holds |
|---|---|
| `data/messages.json` | 138 of Robin's messages: 108 return to an earlier topic and 30 start a new one |
| `data/workers.json` | The 151 workers, oldest first, and the topics each one handled |
| `data/saved_chat.tar.xz` | The conversation Poke saw before each message, and each worker's log |
| `data/baseline.json` | The 1,062 answers unmodified OpenPoke gave |

In `messages.json`, `right` lists the workers that had already handled the topic, and any of them counts.
It comes from OpenPoke's own record of who was given each job. Where Robin covered several topics in one
message, the topics of the workers involved (16 of them) were matched by hand. `topic_began` is the
message that started the topic, so you can check `right` yourself.

## Limits

- **It is harsher than real use.** In the live chat, Poke misplaced 10 of the same 108 messages (9%), with
  102 workers listed on average. Use the eval to compare versions, not to predict a failure rate.
- **It covers one chat and one model.** Another user, or a stronger model than Haiku 5.5, could do better
  or worse. We also chose the topics and wording, so how hard the messages are is partly our choice.
- **It only tests the choice of worker**, not whether the worker then does the job well.
- **There is no second set of messages.** A change tuned on these 138 should be confirmed on a new chat.
- **Some of the past is adjusted.** For early messages, many of the 151 workers didn't exist yet. They keep
  their logs, dated before the chat began, because empty logs would give them away. Dates mentioned
  inside those logs are unchanged.
- **Today's date is real, and the chat is set in 2027.** A change that compares a worker's last use with
  the current date needs a fixed clock before this eval can score it fairly.
