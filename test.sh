#!/usr/bin/env bash
# Runs everything the client libraries are checked with. CI-ready: needs
# python3 (3.10+), go, node (20+) and npm; network only for `npm ci`
# (one pinned dev dependency: typescript).
#
#   sdk/test.sh                 # everything
#   sdk/test.sh python go       # only some of: fixtures python go typescript examples
set -euo pipefail

SDK="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STEPS=("$@")
[ ${#STEPS[@]} -eq 0 ] && STEPS=(fixtures python go typescript examples)

TMP="$(mktemp -d "${TMPDIR:-/tmp}/esrsdk.XXXXXX")"
AGENT_PID=""
cleanup() {
  [ -n "$AGENT_PID" ] && kill "$AGENT_PID" 2>/dev/null || true
  rm -rf "$TMP"
}
trap cleanup EXIT

say() { printf '\n== %s\n' "$*"; }

fixtures() {
  say "fixtures are what reference.py generates"
  python3 "$SDK/conformance/reference.py" "$TMP/fixtures" >/dev/null
  for suite in dotenv coerce names settings; do
    diff -q "$TMP/fixtures/$suite/cases.json" "$SDK/conformance/$suite/cases.json"
  done
  echo ok
}

python() {
  say "python"
  (cd "$SDK/python" && python3 -m unittest discover -s tests)
}

go_() {
  say "go"
  (cd "$SDK/go" && test -z "$(gofmt -l .)" && go vet ./... && go test -race -count=1 ./...)
  (cd "$SDK/examples/go" && test -z "$(gofmt -l .)" && go vet ./...)
}

typescript() {
  say "typescript"
  (cd "$SDK/typescript" && npm ci && npm test | tail -n 9)
}

# The three example apps against one fake agent, over the Unix socket and over
# TCP with the link token: all must print the same line.
examples() {
  say "examples against sdk/testing/fake_agent.py"
  [ -f "$SDK/typescript/dist/index.js" ] || (cd "$SDK/typescript" && npm ci && npm run build)
  (cd "$SDK/examples/typescript" && npm install >/dev/null)
  (cd "$SDK/examples/go" && go build -o "$TMP/example-go" .)

  python3 "$SDK/testing/fake_agent.py" --sock "$TMP/agent.sock" --tcp 127.0.0.1:0 --token esrl_smoke \
    --record "$TMP/requests.jsonl" >"$TMP/agent.out" &
  AGENT_PID=$!
  for _ in $(seq 50); do grep -q '^ready ' "$TMP/agent.out" 2>/dev/null && break; sleep 0.1; done
  local tcp
  tcp="$(sed -n 's/^ready .* tcp=//p' "$TMP/agent.out")"
  [ -n "$tcp" ] || { echo "the fake agent did not start"; exit 1; }

  local want="shop/main loaded: debug=true hosts=a.example,b.example database_url=set token=set"
  run_all() { # name, then the environment for the apps
    local name="$1"; shift
    local out
    for app in python go typescript; do
      case "$app" in
        python) out="$(cd "$TMP" && env -i PATH="$PATH" HOME="$TMP" PYTHONPATH="$SDK/python/src" "$@" python3 "$SDK/examples/python/app.py" 2>&1)" || true ;;
        go) out="$(cd "$TMP" && env -i PATH="$PATH" HOME="$TMP" "$@" "$TMP/example-go" 2>&1)" || true ;;
        typescript) out="$(cd "$TMP" && env -i PATH="$PATH" HOME="$TMP" "$@" node "$SDK/examples/typescript/app.mjs" 2>&1)" || true ;;
      esac
      if [ "$out" != "$WANT" ]; then
        printf 'FAIL %s (%s):\n%s\nwant:\n%s\n' "$name" "$app" "$out" "$WANT"
        exit 1
      fi
    done
    echo "ok   $name"
  }
  WANT="$want" run_all "unix socket" ESR_AGENT_SOCK="$TMP/agent.sock"
  WANT="$want" run_all "tcp + link token" ESR_AGENT_URL="http://$tcp" ESR_AGENT_TOKEN=esrl_smoke
  WANT="esr: warning: secret SERVICE_TOKEN is overridden by the environment
shop/main loaded: debug=false hosts=a.example,b.example database_url=set token=set" \
    run_all "override + report" ESR_AGENT_SOCK="$TMP/agent.sock" SERVICE_TOKEN=local DEBUG=off
  WANT="shop/main loaded: debug=false hosts= database_url=set token=set" \
    run_all "offline" ESR_OFFLINE=1 DATABASE_URL=sqlite:// SERVICE_TOKEN=x

  # Failures read the same in every language.
  WANT="esr: the settings of project \"shop\", version \"main\" cannot be loaded.
  missing: DATABASE_URL
  invalid: DEBUG (expected bool), HOSTS (expected list[str])
Missing values: set them in env-plane for this project, version and environment, or locally in .env or the process environment.
Invalid values: correct them where they are set (the process environment, .env or env-plane)." \
    run_all "invalid settings" ESR_OFFLINE=1 SERVICE_TOKEN=x DEBUG=perhaps HOSTS='["a", 1]'
  WANT="esr: cannot reach the esr agent at $TMP/none.sock: no socket there. Run \`esr login\` to start it and sign in, then start the app again. In a deployment, start the app with \`esr run -- <command>\`. For tests and CI without an agent, set ESR_OFFLINE=1." \
    run_all "no agent" ESR_AGENT_SOCK="$TMP/none.sock"
  WANT="esr: unexpected answer from the esr agent at http://$tcp (status 401, code \"invalid_link_token\"): missing or wrong link token. Check ESR_AGENT_TOKEN: the link token dies with the agent's session; run \`esr link\` on the host to get the current one." \
    run_all "wrong link token" ESR_AGENT_URL="http://$tcp/" ESR_AGENT_TOKEN=esrl_wrong

  # 3 apps x (resolve, resolve, resolve + report, rejected resolve); the reports name the field and nothing else.
  local resolves reports
  resolves="$(grep -c '"path": "/v1/resolve"' "$TMP/requests.jsonl")"
  reports="$(grep '"path": "/v1/overrides"' "$TMP/requests.jsonl" | grep -c '"body": {"fields": \["SERVICE_TOKEN"\], "project": "shop", "version": "main"}')"
  [ "$resolves" = 12 ] && [ "$reports" = 3 ] || { echo "FAIL: $resolves resolve requests, $reports reports"; cat "$TMP/requests.jsonl"; exit 1; }
  if grep -q 'demo-service-token\|"local"' "$TMP/requests.jsonl"; then echo "FAIL: a value was sent to the agent"; exit 1; fi
  echo "ok   requests: 12 resolves, 3 override reports, names only"
}

for step in "${STEPS[@]}"; do
  case "$step" in
    fixtures) fixtures ;;
    python) python ;;
    go) go_ ;;
    typescript) typescript ;;
    examples) examples ;;
    *) echo "unknown step: $step (fixtures python go typescript examples)"; exit 2 ;;
  esac
done
say "all passed: ${STEPS[*]}"
