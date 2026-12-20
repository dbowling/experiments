# gha-ci-hello

A [click](https://click.palletsprojects.com) CLI managed with [uv](https://docs.astral.sh/uv/). It's only the payload for the [gha-ci](../) experiment.

```sh
uv run hello                 # hello world
uv run hello --name you      # hello you
uv run hello --verbose       # adds the Python version and CPU architecture
uv run pytest
```
