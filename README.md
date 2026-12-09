# ezbuy

Command-line client for ezbuy.

## Development

Python 3.14 free-threaded (`3.14t`), managed by [uv](https://docs.astral.sh/uv/).

```bash
uv sync            # create .venv with the 3.14t interpreter
uv run ezbuy       # run the CLI
uv run ezbuy --version
```

Dependencies: [typer](https://typer.tiangolo.com/) (CLI), [rich](https://rich.readthedocs.io/) (output), [httpx](https://www.python-httpx.org/) (HTTP).
