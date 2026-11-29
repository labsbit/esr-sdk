# esr for Go

Typed settings from env-plane. The library asks the local `esr` agent for the
values of your project and version, lets `.env` and the process environment
override them, and fails fast with one error that names every problem.

Its own module, no dependencies.

## Install

```
go get github.com/labsbit/esr-sdk/go@v1.0.0
```

## Coding agents

`esr skill install` (in the project's repository) installs the env-plane
skill for Claude Code, Cursor and Codex. It teaches the agent how to onboard
the project: find the values it reads, upload them with `esr vars`, declare
them with this library and wire `esr run` into tools, Docker and
deployments, without writing secrets into files or transcripts.
`esr skill` prints it.

## Use

```go
import esr "github.com/labsbit/esr-sdk/go"

type Settings struct {
    DatabaseURL string                           // DATABASE_URL, required
    Debug       bool     `esr:"default=false"`   // DEBUG, optional
    Hosts       []string `esr:",default="`       // HOSTS: "a,b" or a JSON array
    Token       string   `esr:"SERVICE_TOKEN"`   // explicit variable name
}

var s Settings
if err := esr.Load(&s, esr.Project("shop"), esr.Version("main")); err != nil {
    log.Fatal(err) // *esr.SettingsError
}
```

Run `esr login` once a day, then start the app. In a deployment start it with
`esr run -- <command>`. Tests and CI without an agent set `ESR_OFFLINE=1` and
provide values through the environment or `.env`.

## Behaviour

- **Project and version are in the code**, the environment never is: it is
  the agent's (`development` after login, `esr env use <name>` to switch, or
  the deployment token's).
- **Tag:** `esr:"[VARIABLE][,default=VALUE]"`; `esr:"default=VALUE"` works
  too; `esr:"-"` skips a field. The default runs to the end of the tag and is
  coerced like any value. Without a variable the field name in upper snake
  case is used (`DatabaseURL` → `DATABASE_URL`, `MyAPIKey` → `MY_API_KEY`).
- **Sources, first hit wins:** process environment, `.env`, agent, default.
  An empty string is a value.
- **`.env`:** `.env` in the working directory, or `esr.EnvFile("…")`, or
  `ESR_ENV_FILE` (empty = no file). No interpolation; invalid lines are
  skipped with a warning that names the line number only.
- **Types:** `string`, `bool` (`1 true t yes y on` / `0 false f no n off`),
  `int`…`int64`, `float32`, `float64`, slices of those (`a,b` or a JSON
  array), pointers to those (optional: `nil` without a value), and for JSON
  values anything `encoding/json` decodes into (`map`, structs, `any`,
  `json.RawMessage`). Embedded structs are flattened. `time.Duration`, `[]byte`
  and unsigned integers are rejected.
- **Errors:** one `*esr.SettingsError` with `Code` (`agent_unavailable`,
  `not_signed_in`, `forbidden`, `not_found`, `version_mismatch`,
  `server_unreachable`, `agent_error`, `invalid_settings`) and, for
  `invalid_settings`, the sorted variable names in `Missing` and `Invalid`.
  The message says what to do (`esr login`, …). The struct is untouched on
  failure. A wrong declaration is an error wrapping `esr.ErrDeclaration`.
- **Secret overrides:** when `.env` or the environment replaces a secret or a
  proxy token with a different value, the library prints
  `esr: warning: secret NAME is overridden by .env` to stderr and reports the
  name to the agent. Overrides are always allowed.
- **Values are never printed**: not in messages, warnings or reports.
- **Finding the agent:** `ESR_AGENT_SOCK`, else `ESR_AGENT_URL` with
  `ESR_AGENT_TOKEN` (Docker Compose, see `esr link`), else
  `~/.esr/agent.sock`. 2 s to connect, 30 s for the answer.

The fixtures in `conformance/` hold all three libraries to the same rules.

## Development

```
go vet ./... && go test -race ./...       # in go/
./test.sh                                 # all libraries, fixtures and examples
```
