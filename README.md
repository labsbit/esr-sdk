# esr-sdk

Client libraries of [env-plane](https://github.com/labsbit): typed settings
and secrets for your app, from the local `esr` agent. Each library asks the
agent for the values of your project and version, lets `.env` and the process
environment override them, and fails fast with one error that names every
problem. None of them has dependencies.

| Language | Install | Docs |
|---|---|---|
| Python 3.10+ | `pip install esr-client-sdk` (module `esr`) | [python/](python/README.md) |
| TypeScript / JavaScript, Node 20+ | `npm install @labsbit/esr` | [typescript/](typescript/README.md) |
| Go | `go get github.com/labsbit/esr-sdk/go@latest` | [go/](go/README.md) |

- `conformance/`: the shared test cases all three libraries pass.
- `examples/`: the same small app in each language.
- `./test.sh`: runs everything.

Releases are published from CI only, with provenance (PyPI Trusted
Publishing, npm provenance). This repository is generated: changes are not
accepted here.
