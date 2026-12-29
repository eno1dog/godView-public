# Contributing

God View is a personal tool shared as it is. Bug reports and small fixes are welcome; for anything larger, open an issue first. To report a bug, use the [short form](../../issues/new?template=bug.yml).

- **Standard library only** in the hub, reporters and gv. `cryptography` (phone push) is the one optional extra. There is no build step.
- **Python 3.9 or newer.**
- Send pull requests to `dev`. `main` is what people install: it only gets commits that passed every test on macOS and Linux, with a release each time.
- Run the tests before a pull request: `python3 -m pytest -q`, and `for t in tests/*.test.js; do node "$t" || break; done`.
- Use made-up names, addresses and paths in tests and examples. `tests/test_no_personal.py` checks for real-looking ones.
- `tests/fresh_install.sh` installs, sets up, updates and removes God View for real. It uses the real home folder and login items, so run it only on a throwaway computer; GitHub runs it for every change.
- If you add a command, tool or route, add it to `godview-docs.html`; a test checks that too.
