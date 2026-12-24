# Agent overload eval

OpenPoke's front agent, Poke, sees the name of every worker (execution agent) ever created. This eval
measures how often it gives a returning message to the right one as that list grows.

## Free score: is the right worker shown?

```bash
python -m evals.shown
```

This puts the saved workers into OpenPoke, builds the page Poke would read for each returning message,
and looks for the right worker's name on it. It runs the code in `server/`, so it scores whatever that
code does now. It makes no AI calls and keeps its files in a temporary folder.

Unmodified OpenPoke always scores 100%, because it shows everyone. Once a change shortens the list, this
says how often the right worker is lost. Read it together with how many workers are shown.

## The setup

Each message is tested with about 10, 50 and all 151 workers. The right one is always included, the
rest are picked at random, and each try has its own list.

Every worker's log stops at the moment Robin wrote. In a list of 151, some workers were really created
after that. They keep their logs, dated before the chat began, as if Robin had used OpenPoke for longer.
With empty logs they would be too easy to rule out.

## Tests

```bash
pip install pytest
python -m pytest tests
```

## The data

It comes from one long chat with unmodified OpenPoke (commit `5b5f635`, every role on Claude Haiku 5.5).
A simulated user, Robin, sent 735 messages over five simulated months, with a fake inbox. The people
and companies are made up.

| File | What it holds |
|---|---|
| `data/messages.json` | 138 of Robin's messages. 108 come back to an earlier topic and 30 start a new one |
| `data/workers.json` | The 151 workers, oldest first, and the topics each one handled |
| `data/saved_chat.tar.xz` | The conversation Poke saw before each message, and each worker's log as OpenPoke wrote it |
| `data/baseline.json` | Which worker unmodified OpenPoke chose: 3 tries per message with about 10, 50 and all workers listed |

In `messages.json`:

- `right` lists the workers that had already handled the topic when Robin wrote. Any of them counts.
  It is empty for a new topic, where a new worker is the right answer.
- `topic_began` is the message that started the topic, so you can check `right` yourself.

`right` comes from OpenPoke's own record of who was given each job. Where Robin covered several topics
in one message, the topics of the workers involved (16 of them) were matched by hand.
