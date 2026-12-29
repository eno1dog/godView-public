# Contributing

God View is a personal tool shared as it is. Bug reports and small fixes are welcome; for anything larger, open an issue first. To report a bug, use the [short form](../../issues/new?template=bug.yml).

- **Standard library only** in the hub, reporters and gv. `cryptography` (phone push) is the one optional extra. There is no build step.
- **Python 3.9 or newer.**
- Run the tests before a pull request: `python3 -m pytest -q`, and `for t in tests/*.test.js; do node "$t" || break; done`.
- Use made-up names, addresses and paths in tests and examples. `tests/test_no_personal.py` checks for real-looking ones.
- If you add a command, tool or route, add it to `godview-docs.html`; a test checks that too.
