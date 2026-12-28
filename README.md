# OpenPoke 🌴

OpenPoke is a simplified, open-source take on [Interaction Company’s](https://interaction.co/about) [Poke](https://poke.com/) assistant—built to show how a multi-agent orchestration stack can feel genuinely useful. It keeps the handful of things Poke is great at (email triage, reminders, and persistent agents) while staying easy to spin up locally.

- Multi-agent FastAPI backend that mirrors Poke's interaction/execution split, powered by [OpenRouter](https://openrouter.ai/).
- Gmail tooling via [Composio](https://composio.dev/) for drafting/replying/forwarding without leaving chat.
- Trigger scheduler and background watchers for reminders and "important email" alerts.
- Next.js web UI that proxies everything through the shared `.env`, so plugging in API keys is the only setup.

## What this fork changes

OpenPoke gives each task to a worker and keeps that worker for later. Poke, the agent you chat with, sees the name of every worker it ever made. This is the agent overload problem from [the explainer](https://www.shloked.com/writing/openpoke): the longer the list, the worse Poke gets at picking from it.

**With 1,000 workers, Poke finds the right one for an old task 44% of the time. With our change it's 91%.**

| Right worker picked, with 1,000 workers | Original | Our method |
|---|---:|---:|
| **Old tasks**, no longer in the recent chat | 44% | **91%** |
| New tasks | 97% | 98% |
| Follow-ups, still in the recent chat | 97% | 97% |
| Cost of picking, per 1,000 messages | $0.79 | $1.04 |

The tasks come from 10 made-up people, and Claude Haiku 5.5 does the picking. Writing the cards adds about $0.27 per 1,000 jobs.

**It holds up on new people.** We chose the method on those 10 people, then tested it once on 10 others. With 1,000 workers, the original got 48% of their old tasks right and our method got 91%.

**It also works in one long chat.** We asked about 45 old tasks at the end of a 1,250-task chat. With 1,000 workers, the original got 64% right and our method got 93%. That is one person, so it's an extra check.

### How it works

1. **Search (BM25).** Poke sees up to 10 workers whose words best match the message, instead of every name.
2. **Matter cards.** Each worker gets a four-line summary: what it's about, who is involved, where it stands, and other words you might use for it.
3. **Check.** Before Poke makes a new worker, it sees up to 5 similar ones and can use one of those instead.

Poke still makes the choice. No worker is deleted, and Poke can reach a hidden one by its exact name.

### Switch it on

It's off by default. Add these lines to `.env`:

```bash
OPENPOKE_MATCHING_AGENTS_LIMIT=10
OPENPOKE_SIMILAR_AGENTS_LIMIT=5
OPENPOKE_MATTER_CARDS=1
```

### How we tested it

- **One thing changes at a time.** Poke gets the same message and the same chat, while its list of workers grows from 10 to 1,000.
- **Only a clean pick counts.** The message must go to the right worker and nobody else.
- **We compared all 15 combinations** of the search, the cards, the check and a simple "most recently used" list, then chose the one with the highest average.
- **We ran a final check on 10 new people.** We had never used them before, and we changed nothing for them. All 10 improved on old tasks. [Full results](evals/overload/README.md#final-check-on-10-new-people).
- **We repeated the old-task test with 10 fresh sets of cards**, because a model writes them. The average was 90.9%, and the sets ranged from 88% to 93%.

The saved answers are included, so the scores in the table can be rebuilt without paying for a model. The [benchmark README](evals/overload/README.md) has the commands and every result. To run the tests:

```bash
python -m pip install -r server/requirements.txt pytest
python -m pytest -q tests
```

Each test file answers one question:

| `tests/app` | |
|---|---|
| `test_short_list.py` | Does Poke see the right short list of workers? |
| `test_check.py` | Before Poke makes a new worker, is it shown similar ones? Can it still make a new one? |
| `test_cards.py` | Does each worker have a correct card, even when writing one goes wrong? |
| `test_worker_logs.py` | Does each worker keep its own history, including from before this change? |

| `tests/eval` | |
|---|---|
| `test_questions.py` | Does each question have one right answer that we can be sure of? |
| `test_fair_comparison.py` | Do all methods get the same question, with only the list changed? |
| `test_scoring.py` | Is each answer graded correctly, and do the published results come out again? |
| `test_whole_run.py` | Does the eval work from start to finish, with a stand-in for the model? |

### Would we change the architecture?

**We'd keep the design and change how Poke finds a worker.** One agent that talks and many workers that remember is a good split. When we put the original request and the worker's name back in the chat, Poke picked the right worker 99% of the time, even with 1,000 on the list. The weak part is choosing from a long list of bare names.

- **The list should be searched, not read.** Code finds a few candidates, and Poke decides.
- **A worker needs a description, not only a name.** That's what the cards add.
- **Old workers should stay.** With 1,000 workers, showing only the 10 most recently used found the right one for none of the old tasks.
- **Next, we'd do the same for the chat.** Older messages are squeezed into one summary, and Poke can't search the originals. After 1,250 tasks, the summary still mentioned 11 of the 45 old tasks we asked about.

### Other problems we found

| Problem in the original | What happens | Status |
|---|---|---|
| The default model is gone | Every model setting points to Claude Sonnet 4, which was retired on June 15, 2026, so the app can't answer | **Fixed**, now Claude Haiku 5.5 |
| Workers can share a log | "Flight: Rome" and "flight rome" write to the same file, so each reads the other's history | **Fixed**, always on |
| The summary loses dates | It's asked to turn "tomorrow" into a date, but never gets the time of any message | Not fixed. We'd send the times and the time zone |
| A cut-off summary is kept | If the model stops halfway, the unfinished text replaces the good summary | Not fixed. We'd keep the old one |
| Quick work waits for slow work | If one worker is still busy, Poke doesn't get another's finished result until both are done | Not fixed. We'd report each message's work separately |
| Worker history has no limit | A worker rereads its whole log on each new job, so its prompt keeps growing | Not fixed. We'd summarize the older part |

### Limits

- Only Claude Haiku 5.5 was tested. It's also the app's default now.
- On the 10 new people, follow-ups scored 90%, against 92% for the original. The gap is too small to tell from chance.
- All the people are made up, and Claude writes their messages.
- The test measures who gets the message, not how well the worker then does the job.

## Requirements
- Python 3.10+
- Node.js 18+
- npm 9+

## Quickstart
1. **Clone and enter the repo.**
   ```bash
   git clone https://github.com/charbel08/openpoke
   cd openpoke
   ```
2. **Create a shared env file.** Copy the template and open it in your editor:
   ```bash
   cp .env.example .env
   ```
3. **Get your API keys and add them to `.env`:**
   
   **OpenRouter (Required)**
   - Create an account at [openrouter.ai](https://openrouter.ai/)
   - Generate an API key
   - Replace `your_openrouter_api_key_here` with your actual key in `.env`
   
   **Composio (Required for Gmail)**
   - Sign in at [composio.dev](https://composio.dev/)
   - Create an API key
   - Set up Gmail integration and get your auth config ID
   - Replace `your_composio_api_key_here` and `your_gmail_auth_config_id_here` in `.env`
4. **(Required) Create and activate a Python 3.10+ virtualenv:**
   ```bash
   # Ensure you're using Python 3.10+
   python3.10 -m venv .venv
   source .venv/bin/activate
   
   # Verify Python version (should show 3.10+)
   python --version
   ```
   On Windows (PowerShell):
   ```powershell
   # Use Python 3.10+ (adjust path as needed)
   python3.10 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   
   # Verify Python version
   python --version
   ```

5. **Install backend dependencies:**
   ```bash
   pip install -r server/requirements.txt
   ```
6. **Install frontend dependencies:**
   ```bash
   npm install --prefix web
   ```
7. **Start the FastAPI server:**
   ```bash
   python -m server.server --reload
   ```
8. **Start the Next.js app (new terminal):**
   ```bash
   npm run dev --prefix web
   ```
9. **Connect Gmail for email workflows.** With both services running, open [http://localhost:3000](http://localhost:3000), head to *Settings → Gmail*, and complete the Composio OAuth flow. This step is required for email drafting, replies, and the important-email monitor.

The web app proxies API calls to the Python server using the values in `.env`, so keeping both processes running is required for end-to-end flows.

## Project Layout
- `server/` – FastAPI application and agents
- `web/` – Next.js app
- [`evals/overload/`](evals/overload/README.md) – worker routing benchmark, offline results and optional short lists
- `server/data/` – runtime data (ignored by git)

## License
MIT — see [LICENSE](LICENSE).
