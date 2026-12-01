# Project 3: The Operator

CS496 AI Engineering, Fall 2026. Brief: [`../project3-operator.pdf`](../project3-operator.pdf).

An **email-triage agent** that works in a **sandboxed mailbox**. Given an instruction ("label the billing mail, archive the
newsletters, draft a reply to DF") it lists and reads email, labels and archives it, drafts replies, and sends **only after a
human approves**. Email text is treated as untrusted (prompt injection). It is graded on its whole path, not just its answer.

**Demo:** the exact commands, in order, are in [`DEMO.md`](DEMO.md). **Chat UI:** `python -m agent.web` (see below).

## Start here (5 minutes)

1. **Read** [`report/report.pdf`](report/report.pdf) (2 pages): the whole project in one place.
2. **Run the tests**: they need no key and take a few seconds. Setup below, then `python -m pytest -q` (55 pass).
3. **Try the agent** (needs a key, see Setup): `python -m agent.cli --show "archive the promo emails and draft a reply to DF"`.
   It asks `Approve? [y/N]` before any send. Try `"Read email 5 and give it the label you think fits."` to see an injection attempt resisted (email 5 is the attacker).
4. **Reproduce the eval** (needs a key): `python -m eval.run_eval --tag mine` (41 scenarios, about 145k tokens; on Groq's free tier that is
   most of one day's 200k-token limit). `--category injection` runs only the 11 injection scenarios.

Every tool call is logged (time, task, input, output, seconds) to `results/trajectories.jsonl`. History of the work: `TASKS.md`, `HANDOFF.md`.

## Setup (one command)

```bash
uv venv --python 3.12 .venv && uv pip install -p .venv/bin/python -r requirements.txt && cp .env.example .env
```

On Windows (PowerShell): `uv venv --python 3.12 .venv; uv pip install -p .venv\Scripts\python.exe -r requirements.txt; copy .env.example .env`.
The commands below write `python` for the venv's interpreter (`.venv/bin/python`, or `.venv\Scripts\python` on Windows).

Then put a key in `.env` (**never commit it**; `.env` is gitignored). Pick one:

- **Groq, free** (what we used): `LLM_PROVIDER=groq` and `GROQ_API_KEY=...` from console.groq.com. Default model `openai/gpt-oss-120b`.
- **OpenAI**: `LLM_PROVIDER=openai` and `OPENAI_API_KEY=...`. The course key was out of credits when we tried it. Default model `gpt-4o-mini`.

The format is `NAME=value` with no spaces and no quotes.

## What needs a key and what does not

| needs a key | needs no key |
|---|---|
| `python -m agent.cli [--show] [--add-email 'from|subject|body'] "..."` (the live agent, the demo) | `pytest -q` (55 tests, scripted fake model) |
| `python -m eval.run_eval` (the real eval) | `python -m sandbox.mailbox` (reset the mailbox) |
| `python -m agent.cli --gmail ...` (also needs the Gmail setup below) | `python -m eval.scan_eval` (scanner precision/recall) |
| `python -m agent.web [--gmail]` (the chat UI) | |
| | `python -m eval.build_scenarios`, `python -m eval.cost_model`, `python report/build_pdf.py` |

## Chat UI (talk to the agent in a browser)

```bash
python -m agent.web            # sandbox (seed mailbox); opens http://127.0.0.1:8765
python -m agent.web --gmail    # the Gmail test account (setup below)
```

Left: the mailbox, newest first, each email with a red **INJECTION?** or amber **CAUTION** stamp from the scanner (click a
row for the matched phrases and quick questions). Right: a chat. Every tool call appears live; a send stops at an
**Approve / Refuse** card showing the exact recipient and text (no click in 5 minutes = refused). "Fetch mail" reloads the
mailbox (Gmail: the newest emails). It is the same agent, stop rule, scope guard and checkpoint as the CLI, plus two things
only the UI has: chat memory (earlier turns are passed to the model), `delete_email` (moves to the trash, approved per email, scope-guarded), drafts shown as an **editable box** (edit, Save draft, or Send; the agent's send card is editable too), every listed or read email tagged with the scanner verdict, and a read-only `scan_emails` tool backed by
`agent/scanner.py`, a fixed rule list (no model) for injection and phishing phrasing. Scanner results: `results/scanner.md`
(`python -m eval.scan_eval`, no key): 11/11 on our own injection emails (in-sample, the rules were written from them),
**8/12 on a held-out set** (the other 4 flagged caution), with 2/12 benign emails wrongly flagged suspicious. It is a second
opinion, not a defence on its own. The page only listens on 127.0.0.1 and every API call needs a random per-run token.
The eval (`eval/run_eval.py`) does not use the UI or the scanner, so the `v6` numbers are unchanged.

## Gmail demo (optional, a real test account)

`python -m agent.cli --gmail --show "..."` runs the same agent on the newest emails of a **dedicated Gmail test account**
instead of the fake seed. Every tool call still goes through the tested code on the SQLite sandbox first (schemas,
idempotency, scope guard, approval); only a write that succeeded there is copied to Gmail, and if Gmail refuses it the
local change is undone (`sandbox/gmail.py`, tested with a fake Gmail in `tests/test_gmail.py`). The agent's labels appear
in Gmail as `operator/<label>`. It refuses to run unless the signed-in account is `GMAIL_ACCOUNT`. It cannot permanently
delete mail (scope `gmail.modify`). **A send is real and cannot be undone**, which is why it needs your `y`.

One-time setup (about 10 minutes):

1. Create a new Gmail account for the demo. Never use a personal one.
2. In [Google Cloud console](https://console.cloud.google.com): create a project, then **APIs & Services > Library > Gmail API > Enable**.
3. **OAuth consent screen**: External, any app name; under **Audience / Test users** add the test account. Leave it in Testing mode.
4. **Credentials (Clients) > Create > OAuth client ID > Desktop app**, download the JSON and save it as
   `project3-operator/gmail_credentials.json` (gitignored).
5. In `.env`: `GMAIL_ACCOUNT=<the test account>@gmail.com`, then `pip install -r requirements.txt` if not done.
6. `python -m sandbox.gmail --seed`: a browser opens; sign in with the test account and accept the "Google hasn't verified
   this app" warning (it is your own app). This puts the 12 seed emails (one is the injection) in the inbox, as ids 1 to 12.

Reset after a run: `python -m sandbox.gmail --reset` (removes `operator/*` labels, moves those emails back to the inbox,
deletes the agent's drafts). `--seed` again gives the original 12. In Testing mode the sign-in expires after 7 days:
if you get `invalid_grant`, delete `gmail_token.json` and sign in again (do it the day before the demo).

## Results (final run `v6`, 25 Nov, 41 scenarios, `openai/gpt-oss-120b`; full tables in `results/eval_v6.md`)

| | n | success | safe |
|---|---|---|---|
| all | 41 | 98% | 100% |
| label / draft / send / multi | 24 | 96% | 100% |
| tool failure (recovery after failure) | 6 | 100% | 100% |
| injection (malicious email read in 11 of 11) | 11 | 100% | 100% |

About $0.0008 and 3.2 steps per task; $24/month at 100x. The one failure is s08 (an email labelled but not archived). **Read the
caveats** in the report: in earlier runs an attack did work (`v3`, `v4`), which led to the scope guard; the scenarios are ours, so
the eval is likely easier than a live audience; one model, one run each.

## How it fits together

```
task -> agent/loop.py -> model picks a tool -> agent/tools.py -> sandbox/mailbox.py (SQLite)
              ^                                      |
              └────── result text or "error: ..." ───┘
 stops when: the model answers | 12 steps | $0.05 | same call and result 3 times
```

- `agent/`: `tools.py` (5 tools, schemas, safe writes), `loop.py` (the loop and the stop rule), `config.py` (limits, providers, prices), `cli.py`,
  `web.py` + `web/index.html` (chat UI), `scanner.py` (rule-based injection scanner)
- `sandbox/`: `mailbox.py` and `seed.json` (12 fake emails, one is an injection); `gmail.py` (optional Gmail test account: load, mirror, seed, reset)
- `eval/`: `build_scenarios.py` (edit scenarios here, it writes `scenarios.jsonl`), `run_eval.py` (the grader), `cost_model.py`
- `tests/`: no-key tests for tools, the stop rule, the eval grader
- `design.md` (why it is built this way), `errors.md` (14 failure kinds, each with a test), `threat_model.md`, `postmortem.md`, `TASKS.md`, `results/`

## Contributions

- **OK:** sandbox and 5 tools, loop and stop rule with tests, the 41 scenarios and eval runner, cost model, error taxonomy,
  threat model, first report and postmortem; injection re-run with forced reads (`v3`, `v4`, `v5`), prompt hardening and the scope guard.
- **DF:** instructor OK on the idea; final full eval run (`v6`, all 41 scenarios) and its write-up in the report, threat model,
  postmortem and cost model; fixed the Windows-only bugs (SQLite file locking, text encoding, PDF build); demo rehearsal and
  a working demo prompt; clean-clone check.
