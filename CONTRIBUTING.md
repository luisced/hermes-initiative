# Contributing

Thanks for helping. Issues and pull requests are welcome in English or Spanish.

## Reporting a problem

Use the [bug form](https://github.com/luisced/hermes-initiative/issues/new?template=bug_report.yml). Say what you wrote, what you
expected and what happened. **Change names, companies and dates first:** issues are public, and your journal is not.

For anything that could expose private text or secrets, read [SECURITY.md](SECURITY.md) before writing.

## Pull requests

- One change per pull request. For anything big, open an issue first.
- Add a test that fails without your change.
- Say what you ran and where. If you did not run it with Hermes, say so.
- Add a line under "Unreleased" in [CHANGELOG.md](CHANGELOG.md).
- Contributions written with an AI assistant are fine if you read them and can answer for them.

## Tests

```sh
python -m unittest discover -s tests -t .
```

They use a disposable home and need nothing installed. Without Hermes, the tests that need it are skipped. GitHub runs them that way on
Linux and macOS, so before merging run them once with Hermes' own Python too. Then check the manifest:

```sh
hermes plugins validate .
```

## Where things are

| Folder | What it holds |
|---|---|
| `initiative/` | The journal, the tools, `/initiative` and `hermes initiative` |
| `ops/` | The scheduled routines and what they read |
| `tests/` | One file per area |
| `docs/media/` | Banner and icon |

`setup` copies `initiative/` and `ops/` to a private folder and the routines run that copy, so test your change after running `setup`.
A new module has to be added to `RUNTIME` in `initiative/setup.py`.

## Rules to keep

- It writes only to the owner's Inbox. It never contacts anyone else.
- A delivery that could not be confirmed is never repeated on its own.
- It never closes a matter by itself.
- Private folders are opened without following links. Do not relax that to make a test pass.
- Text that looks like a secret does not reach the journal or a model.
- Examples in tests, comments and docs are invented. Never paste a real chat.
