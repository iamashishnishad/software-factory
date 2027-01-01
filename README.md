# Software Factory

Give it a ticket. AI agents write the spec, code and tests. You approve twice. It merges into your **local git repo**. No GitHub needed.

**[See the live site](https://software-factory-site.ashishnishad466.workers.dev/)** and try a sample ticket with the 3D team.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/how-it-works-dark.svg">
  <img src="docs/how-it-works-light.svg" alt="Ticket, AI writes the spec, you approve the spec, AI builds and checks the code (up to 3 tries), you approve the code, merged into your local git repo">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/studio-dark.png">
  <img src="docs/studio-light.png" alt="The web page with sample tickets: six AI warriors in a row. The ones at work are lit up, and under each name is what they are doing now">
</picture>

**No API key needed.** It connects to your own Claude Code through an MCP server and uses your Claude subscription.

## Quick start

Works on macOS, Linux, or Windows with WSL2. You need Docker (running), [uv](https://docs.astral.sh/uv/), git, make, and [Claude Code](https://code.claude.com/docs) with a Claude subscription (Pro is enough). No API key.

```bash
curl -fsSL https://raw.githubusercontent.com/iamashishnishad/software-factory/main/install.sh | bash
cd software-factory
make ui        # opens the web page; leave this running
```

The installer downloads this repository, then sets up the packages, database, sandbox and a small demo repo. It names any program you are missing and is safe to run again. To read it first, clone the repository and run `./install.sh` there.

**Something not working?** Run `make doctor`. It checks Docker, the database, folders, repos and ports, and says how to fix each problem.

Open Claude Code in this folder and approve the `software-factory` server and the project's hooks (`/mcp` shows the server's status). Then ask:

> Use the software factory to add GET /version to demo-api

Claude writes a spec and stops. Read and approve it on the web page, and Claude continues by itself. It builds the code, runs the checks and stops again. Approve once more to merge.

To skip asking each time, tell Claude once: `Watch the software factory for new tickets`. While that session stays open, tickets you create on the page start by themselves.

**macOS:** if Docker says "operation not permitted", it cannot read your Documents, Desktop or Downloads folder. The installer avoids this for you. To do it by hand, put this in `.env`, with your own full path: `FACTORY_WORK_ROOT=/Users/YOU/.software-factory/work`

**From another folder:** the server connects by itself only when Claude Code is opened in this folder. To use it everywhere, run this once with your own path. Claude then asks its permission questions in its own window, and the page does not show what it reads.

```bash
claude mcp add --scope user software-factory -- uv --directory /full/path/to/software-factory run factory mcp
```

**After an update** (`git pull`), restart `make ui` and your Claude Code sessions. An old session keeps running the old code.

## The team on the page

| Agent | Job |
|---|---|
| Arjun | Explores your code and writes the spec |
| Leonidas, Tomoe, Ragnar, Boudica | Write the code and tests |
| Mulan | Reviews the code |

Each of them is Claude; the names only show who does what. An agent lights up only while Claude really works on that step or when something is ready for you. Its eyes show which: they scan while it reads, look down while it writes, and smile when it is your turn.

- **See what they do.** Under each name is the file being read or changed, or what Claude says it is doing. Click an agent to open its ticket. The ticket keeps the full list.
- **You decide.** Arjun brings you the spec and Mulan brings you the code. Nothing is built or merged until you approve. Claude has no approve tool, on purpose.
- **Questions come to the page, not the chat.** Answer a spec's questions right under them. Permission questions, and questions in the middle of a step, pop up. If the page is closed, Claude Code asks for permissions in its own window.
- **Add documents to a ticket.** Drop a PDF, a Word file (.docx) or a text file on the new ticket form. Claude gets the text, up to about 50 pages in total, but not the pictures. Scanned pages have no text.
- **Big tickets get several agents at once.** The spec splits the work into 2 to 4 parts with separate files, and you approve the split with the spec. A lead agent combines the parts, then the checks and the review run on the result. This uses up your Claude plan faster.
- **Run the app** on a finished ticket starts that version in a locked container with no internet, so you can try it before you approve. One app runs at a time.
- **Stop** ends the running step, and **Start again** runs it from the beginning. Claude Code may finish the action it is on; press Esc there to interrupt it at once.

## Good to know

- **A ticket says "Waiting for Claude"?** No Claude Code session has picked it up. Open one in this folder and send the message shown on the ticket.
- Claude runs `factory wait` in the background to notice your decisions and new tickets. Claude Code may ask you to allow that command; it only waits.
- Two hooks in `.claude/settings.json` connect Claude Code to the page. One shows its permission questions. The other notes what it reads and searches in a ticket's folder, and cannot block or change anything.
- One session works on one job at a time. Closing it gives the job back; unsubmitted edits are lost.
- **Less isolated than the API key route:** Claude edits `var/work/JOB/tree` on your computer, under Claude Code's own permissions, not in a container. Checks still run in the sandbox.
- Dollar limits do not apply; usage counts toward your Claude plan.
- Do not run `make worker` at the same time: it would take jobs and use the API key.

## Use it with an API key instead

A worker runs the AI steps in containers, paid through an [Anthropic Console](https://platform.claude.com) API key.

```bash
cp .env.example .env      # fill in ANTHROPIC_API_KEY
make setup && make demo
make worker               # leave this running
```

In a second terminal, use `make ui` or these commands:

```bash
uv run factory submit demo-api "Add GET /version" -b "Return the app version as JSON"
uv run factory list
uv run factory show JOB        # read the spec
uv run factory approve JOB     # start the build
uv run factory diff JOB        # read the code
uv run factory approve JOB     # merge into main
```

Other commands: `changes JOB "feedback"`, `stop JOB` (the running step), `retry JOB --add-budget 2`, `cancel JOB` (for good), `show JOB --full` (logs).
HTTP API: set `FACTORY_API_TOKEN` in `.env`, run `make api`, then open http://127.0.0.1:8000/docs.

## Add your own repo

1. Put a git clone in `var/repos/` (or change `FACTORY_REPOS_ROOT`).
2. Commit a `factory.toml` on your base branch. Copy `examples/demo-api/factory.toml`.
3. To get a **Run the app** button, say how to start the app in its `[run]` part. The app runs offline, in the image, which must have Python 3.
4. Checks run **offline**. Add the packages your repo needs to `sandbox/Dockerfile`, or build your own image and name it in `factory.toml`.

Better tests in your repo mean better results. The factory can only catch what the checks and the review can see.

## Safety

| Risk | Protection |
|---|---|
| Bad code reaches main | Two human approvals, your checks, a separate AI reviewer, fast-forward only |
| Agent harms your computer | API key route: throwaway container: no root powers, read-only system, limits on CPU, memory and time. Claude Code route: its own permission questions |
| Agent weakens the checks | `factory.toml` is read from your base branch, and changing it fails the attempt |
| Agent plants git hooks | Git data is kept outside the container; any new `.git` stops the job |
| Cost runs away | Limit per step, per job and per number of attempts |
| Worker crashes | Another worker picks the job up when its lease runs out; an old worker cannot overwrite it |

Known limits:

- **With an API key, the agent container has internet access and your key**, because it must call the AI. A malicious ticket or repo could try to leak them. Use a separate key with a low spend limit, keep secrets out of the repo, and only use repos and tickets you trust. Checks have no network and no key.
- Costs are Claude Code's own estimates and one step can go slightly over its limit.
- Agents run without the repo's Claude hooks, MCP servers and skills.
- It runs on one computer for one user. The API listens on 127.0.0.1 only.

## Code map

| File | Job |
|---|---|
| `factory/pipeline.py` | The stages and the fix loop. Start here |
| `factory/agent.py` | Prompts and the Claude Code call |
| `factory/sandbox.py` | Docker isolation |
| `factory/gitops.py` | Workspaces, diff, merge |
| `factory/store.py` | Job states, leases, audit log |
| `factory/worker.py` | Worker loop, heartbeat, crash handling |
| `factory/mcp_server.py`, `handoff.py` | Claude Code as the AI worker, over MCP |
| `factory/ui.html`, `watch.py` | The web page, and the live file tracking behind it |
| `factory/agents`, `art` | The agent portraits, and the code that draws them |
| `factory/docs.py` | Reads the text of uploaded documents |
| `factory/runner.py` | Runs the finished app so you can try it |
| `factory/looking.py` | Notes which files Claude reads and searches, so the page can show it exploring |
| `factory/permission.py` | Shows Claude's permission questions on the web page |
| `factory/service.py`, `cli.py`, `api.py` | Ways to use it |
| `install.sh`, `factory/doctor.py` | The installer and the setup check |

Postgres is also the job queue, so there is no Redis to run.

To change an agent's portrait, edit `art/agents.html` and run `uv run --no-project --with playwright python art/render.py`. It needs Chrome.

`make check` runs lint, types and tests. To test on Postgres, set `TEST_DATABASE_URL` to an **empty** database, because the tests drop its tables.

## Feature tracker

Update this list in the same change as the feature.

**Done**

| Feature | Since |
|---|---|
| Ticket to merged code, with two human approvals and up to 3 tries | 2026-12-30 |
| Checks in a locked sandbox, and a separate AI review | 2026-12-30 |
| Works with a Claude subscription, without an API key | 2026-12-30 |
| One-command install and `make doctor` | 2027-01-01 |
| Several agents at once on big tickets | 2027-01-01 |
| Claude continues by itself after you approve | 2027-01-01 |
| Stop a running step, and start it again | 2027-01-01 |
| Run the finished app from the page | 2027-01-01 |
| A team of 3D agents that shows what each one is doing | 2027-01-01 |
| Claude's questions are answered on the page | 2027-01-01 |
| New tickets start by themselves while Claude watches | 2027-01-01 |
| Documents on a ticket: PDF, Word and text | 2027-01-01 |

**Built, needs more testing**

| Feature | What is missing |
|---|---|
| Permission questions in a pop-up | A full test with a real Claude Code session. So far a script played Claude Code |
| Windows with WSL2 | Nobody has tried the install there yet |
| The web page in Safari and Firefox | Tested only in Chrome |

**Planned**

| Feature | Priority |
|---|---|
| Add a repo from the web page | High |
| Start a new project from an idea | High |
| Ready-made setups for more languages, Node and TypeScript first | High |
| GitHub issues in, pull requests out | Medium |
| Claude Code builds in a container | Medium |
| Team use with logins | Low |
| Other AI models | Low |

Want to help, or missing something? [Open an issue](https://github.com/iamashishnishad/software-factory/issues).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
