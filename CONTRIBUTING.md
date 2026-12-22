# Contributing

Thank you for helping. A few rules keep the tool safe for everybody's models.

## No real model data

Never put files from a real TM1 model into an issue, a pull request or a commit:
no `.cub`, `.dim`, `.pro`, `.cho`, `.RUX`, `tm1s.cfg`, logs, screenshots or
element names of a customer model. Reproduce a problem with the synthetic model
of `tests/fixture.py` and extend it if it lacks what you need. If a problem only
shows on a real model, describe the structure (number of dimensions, file
sizes, the message), not the content.

## Before a pull request

Run the tests (Linux or WSL; `prlimit` limits memory to 2 GB):

```bash
prlimit --as=2000000000 python3 tests/edit.py
prlimit --as=2000000000 python3 tests/compare_check.py
prlimit --as=2000000000 python3 tests/gui_check.py
python3 tests/ui_check.py                   # needs Playwright with Chromium
```

If you changed `tm1files/dim.py` or `tm1files/cub.py`, also run the round trip
on every model you have access to; it changes nothing:

```bash
prlimit --as=2000000000 python3 tests/roundtrip.py /path/to/model/data
```

The same checks run on every push (`.github/workflows/tests.yml`), without
real models.

## Style

- Standard library only. A new dependency needs a very good reason.
- No step reads a whole large file into memory; see `CLAUDE.md` under
  "Large dimensions" and the header comments of `dim.py` and `cub.py`.
- Change only what the task needs; keep the surrounding code as it is.
- New behaviour gets a check in the tests above.
- Code, comments, texts and commit messages in English. Commit messages follow
  [Conventional Commits](https://www.conventionalcommits.org/) (`fix: …`,
  `feat: …`, `docs: …`).
- `CLAUDE.md` describes how the code works and why; update it when you change
  a rule it states.

## Reporting a bug

Use the issue template. For a security problem see [SECURITY.md](SECURITY.md).
