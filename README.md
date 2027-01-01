# Software Factory

Give it a ticket. AI agents write the spec, code and tests. You approve twice. It merges into your **local git repo**. No GitHub needed.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/how-it-works-dark.svg">
  <img src="docs/how-it-works-light.svg" alt="Ticket, AI writes the spec, you approve the spec, AI builds and checks the code (up to 3 tries), you approve the code, merged into your local git repo">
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

Open Claude Code in this folder and approve the `software-factory` server and the project's hook (`/mcp` shows the server's status). Then ask:

> Use the software factory to add GET /version to demo-api

Claude writes a spec and stops. Read and approve it on the web page, and Claude continues by itself. It builds the code, runs the checks and stops again. Approve once more to merge.

On the page you can watch each step live: notes, files as they change, checks. While a job is running, Claude's permission questions pop up there too, with Allow and Deny (the hook is in `.claude/settings.json`). If the page is closed, Claude asks in its own window as usual. Claude has no approve tool, on purpose.

**macOS:** if Docker says "operation not permitted", it cannot read your Documents, Desktop or Downloads folder. The installer avoids this for you. To do it by hand, put this in `.env`, with your own full path: `FACTORY_WORK_ROOT=/Users/YOU/.software-factory/work`

**From another folder:** the server connects by itself only when Claude Code is opened in this folder. To use it everywhere, run this once with your own path. Claude then asks its permission questions in its own window, not on the page.

```bash
claude mcp add --scope user software-factory -- uv --directory /full/path/to/software-factory run factory mcp
```

Good to know:

- Do not run `make worker` at the same time: it would take jobs and use the API key.
- **You can watch the team work.** The web page shows the agents in a 3D studio: Arjun writes specs, Leonidas, Tomoe, Ragnar and Boudica build, and Mulan reviews. Each one is Claude, and looks busy only while that step is really running. When a spec or the code is ready, they bring it to your desk. While they explore, you see each file they read and what they search for (a second hook in `.claude/settings.json` notes this; it cannot block or change anything).
- **Big tickets are built by several agents at once.** The spec splits the work into 2 to 4 parts with separate files, and you approve the split with the spec. A lead agent then combines the parts, and the checks and review run on the result. Small tickets use one agent. Several agents use up your Claude plan faster.
- **Questions come to the page, not the chat.** Answer a spec's questions right under them. If Claude needs something in the middle of a step, it pops up on the page.
- **New tickets start by themselves** while a Claude Code session is open. Once, tell it: `Watch the software factory for new tickets`.
- To continue by itself, Claude runs `factory wait` in the background. Claude Code may ask you to allow that command; it only waits. If the session was closed, open a new one and ask it to continue the job.
- **Run the app** on a finished ticket starts that version in a locked container with no internet, so you can try it before you approve it. One app runs at a time.
- **Stop** on a ticket ends the running step, and **Start again** runs it from the beginning. Claude Code may finish the action it is on; press Esc there to interrupt it at once.
- One session works on one job at a time. Closing it gives the job back; unsubmitted edits are lost.
- **Less isolated than the API key route:** Claude edits `var/work/JOB/tree` on your computer, under Claude Code's own permissions, not in a container. Checks still run in the sandbox.
- Dollar limits do not apply; usage counts toward your Claude plan.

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
| `factory/ui.html`, `scene.js`, `watch.py` | The web page, its 3D studio, and the live file tracking behind it |
| `factory/runner.py` | Runs the finished app so you can try it |
| `factory/looking.py` | Notes which files Claude reads and searches, so the page can show it exploring |
| `factory/permission.py` | Shows Claude's permission questions on the web page |
| `factory/service.py`, `cli.py`, `api.py` | Ways to use it |
| `install.sh`, `factory/doctor.py` | The installer and the setup check |

Postgres is also the job queue, so there is no Redis to run.

`make check` runs lint, types and tests. To test on Postgres, set `TEST_DATABASE_URL` to an **empty** database, because the tests drop its tables.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
