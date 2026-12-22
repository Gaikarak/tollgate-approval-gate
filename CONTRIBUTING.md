# Contributing

```bash
pip install -r requirements.txt ruff pytest pre-commit
pre-commit install          # optional: runs ruff on each commit
ruff check . && ruff format --check . && python -m pytest
```

- Work on a branch and open a pull request; CI must pass on Python 3.11 and 3.12.
- A bug fix starts with a failing test that reproduces it.
- Commit messages are imperative and say why, for example `Write checkpoints synchronously so a kill cannot lose a step`.
- Do not hand-edit `docs/proof/` outputs; regenerate them from a real run.
