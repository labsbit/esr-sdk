# esr for Python

Typed settings from env-plane. The library asks the local `esr` agent for the
values of your project and version, lets `.env` and the process environment
override them, and fails fast with one error that names every problem.

Python 3.10+, standard library only, typed (`py.typed`).

## Install

From PyPI (the package is `esr-client-sdk`, the module is `esr`):

```
pip install esr-client-sdk
```

## Coding agents

`esr skill install` (in the project's repository) installs the env-plane
skill for Claude Code, Cursor and Codex. It teaches the agent how to onboard
the project: find the values it reads, upload them with `esr vars`, declare
them with this library and wire `esr run` into tools, Docker and
deployments, without writing secrets into files or transcripts.
`esr skill` prints it.

## Use

```python
from esr import BaseSettings, field

class Settings(BaseSettings, project="shop", version="main"):
    database_url: str                             # DATABASE_URL, required
    debug: bool = False                           # DEBUG, optional
    hosts: list[str] = []                         # HOSTS: "a,b" or a JSON array
    token: str = field(variable="SERVICE_TOKEN")  # explicit variable name

settings = Settings()        # loads once; raises esr.SettingsError
print(settings.debug)
```

Run `esr login` once a day, then start the app. In a deployment start it with
`esr run -- <command>`. Tests and CI without an agent set `ESR_OFFLINE=1` and
provide values through the environment or `.env`.

## Behaviour

- **Project and version are in the code**, the environment never is: it is
  the agent's (`development` after login, `esr env use <name>` to switch, or
  the deployment token's).
- **Variable of a field:** its name in upper snake case (`database_url` →
  `DATABASE_URL`), or `field(variable="…")`. Lookups are case-sensitive.
- **Sources, first hit wins:** process environment, `.env`, agent, default.
  An empty string is a value. Defaults are used as declared.
- **`.env`:** `.env` in the working directory, or `env_file="…"` in the class
  statement, or `ESR_ENV_FILE` (empty = no file). No interpolation; invalid
  lines are skipped with a warning that names the line number only.
- **Types:** `str`, `int`, `float`, `bool` (`1 true t yes y on` / `0 false f
  no n off`), `list[str|int|float|bool]` (`a,b` or a JSON array), and JSON
  values (`esr.Json`, `dict`, `Any`). `T | None` is `T`; give it a default.
- **Errors:** one `SettingsError` with `code` (`agent_unavailable`,
  `not_signed_in`, `forbidden`, `not_found`, `version_mismatch`,
  `server_unreachable`, `agent_error`, `invalid_settings`) and, for
  `invalid_settings`, the sorted variable names in `missing` and `invalid`.
  The message says what to do (`esr login`, …).
- **Secret overrides:** when `.env` or the environment replaces a secret or a
  proxy token with a different value, the library prints
  `esr: warning: secret NAME is overridden by .env` and reports the name to
  the agent. Overrides are always allowed.
- **Values are never printed**: not in messages, warnings, reports or the
  `repr` of a settings object. Settings objects are read-only.
- **Finding the agent:** `ESR_AGENT_SOCK`, else `ESR_AGENT_URL` with
  `ESR_AGENT_TOKEN` (Docker Compose, see `esr link`), else
  `~/.esr/agent.sock`. 2 s to connect, 30 s for the answer.

The fixtures in `conformance/` hold all three libraries to the same rules.

## Development

```
python3 -m unittest discover -s tests     # in python/
./test.sh                                 # all libraries, fixtures and examples
```
