# Contributing

Bug reports, ideas and pull requests are welcome. For a large change, open an issue first so we can agree on the approach.

## Set up

Follow the [README](README.md#quick-start), then run the checks:

```bash
make check    # lint, formatting, types and tests; needs git, but not Docker or an API key
```

`factory/pipeline.py` is the best place to start reading.

## Pull requests

- Keep each pull request to one change, and add a test for it.
- `make check` must pass. GitHub runs the same checks.
- If you change `factory/models.py`, add a migration in `migrations/versions/`.
- Keep the two human approvals. Do not add a way for an AI to approve its own work.
- Never commit `.env`, keys or tokens.

By contributing, you agree that your work is released under the [MIT License](LICENSE).
