package esr

// Loading (docs/contracts.md §8.2) and errors (§8.5), independent of how the
// settings were declared.

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"syscall"
	"unicode"
)

// Codes of a SettingsError.
const (
	CodeAgentUnavailable  = "agent_unavailable"  // cannot connect to the agent
	CodeNotSignedIn       = "not_signed_in"      // the agent has no session, or it expired
	CodeForbidden         = "forbidden"          // no access to the project or environment
	CodeNotFound          = "not_found"          // unknown project or version
	CodeVersionMismatch   = "version_mismatch"   // deployment token is for another project, version or environment
	CodeServerUnreachable = "server_unreachable" // the agent cannot reach the server and may serve nothing
	CodeAgentError        = "agent_error"        // any other answer of the agent
	CodeInvalidSettings   = "invalid_settings"   // fields missing or not coercible
)

// SettingsError is the one error Load fails with. Its message says what to do
// and never contains a value.
type SettingsError struct {
	// Code is one of the Code… constants.
	Code string
	// Missing and Invalid hold variable names, sorted (CodeInvalidSettings).
	Missing []string
	Invalid []string

	message string
}

func (e *SettingsError) Error() string { return e.message }

// fieldSpec is one declared field.
type fieldSpec struct {
	name     string
	variable string
	typ      string // typeStr … typeJSON
	// decode coerces a source string to the field's value.
	decode     func(raw string) (any, bool)
	hasDefault bool
	def        any
}

type declaration struct {
	project, version string
	envFile          string
	hasEnvFile       bool
	fields           []fieldSpec
}

// runtime is the process as the loader sees it; tests substitute it.
type runtime struct {
	lookup func(string) (string, bool) // the process environment
	stderr io.Writer
	cwd    string // "" = the working directory
}

func processRuntime() runtime {
	return runtime{lookup: os.LookupEnv, stderr: os.Stderr}
}

func (rt runtime) warn(format string, args ...any) {
	fmt.Fprintf(rt.stderr, "esr: warning: "+format+"\n", args...)
}

// clip makes agent-supplied text fit for a message: one line, printable,
// bounded.
func clip(text string, limit int) string {
	text = strings.TrimSpace(strings.Map(func(r rune) rune {
		if unicode.IsPrint(r) {
			return r
		}
		return ' '
	}, text))
	if r := []rune(text); len(r) > limit {
		return string(r[:limit]) + "…"
	}
	return text
}

func unavailable(a *agent, reason string) *SettingsError {
	if a != nil && a.sock == "" {
		return &SettingsError{Code: CodeAgentUnavailable, message: fmt.Sprintf(
			"esr: cannot reach the esr agent at %s (ESR_AGENT_URL): %s. "+
				"On the host, run `esr login` and then `esr link`, and put the ESR_AGENT_URL and ESR_AGENT_TOKEN it "+
				"prints into the container's environment. For tests and CI without an agent, set ESR_OFFLINE=1.",
			a.address(), reason)}
	}
	where := ""
	if a != nil {
		where = " at " + a.address()
	}
	return &SettingsError{Code: CodeAgentUnavailable, message: fmt.Sprintf(
		"esr: cannot reach the esr agent%s: %s. "+
			"Run `esr login` to start it and sign in, then start the app again. In a deployment, start the app with "+
			"`esr run -- <command>`. For tests and CI without an agent, set ESR_OFFLINE=1.", where, reason)}
}

type errorEnvelope struct {
	Error *struct {
		Code    *string `json:"code"`
		Message *string `json:"message"`
	} `json:"error"`
}

func agentFailure(d declaration, a *agent, status int, body []byte) *SettingsError {
	var env errorEnvelope
	_ = json.Unmarshal(body, &env) // wrong types leave the fields nil
	code, message := "", ""
	if env.Error != nil {
		if env.Error.Code != nil {
			code = *env.Error.Code
		}
		if env.Error.Message != nil {
			message = clip(*env.Error.Message, 200)
		}
	}
	p, v := d.project, d.version
	if status != 200 {
		switch code {
		case "not_signed_in":
			return &SettingsError{Code: CodeNotSignedIn, message: "esr: the esr agent is not signed in. Run `esr login`, then start the app again."}
		case "session_expired":
			return &SettingsError{Code: CodeNotSignedIn, message: "esr: your esr session has expired. Run `esr login`, then start the app again."}
		case "forbidden":
			where := "the agent's current environment (see `esr status`)"
			if env := environmentOf(a); env != "" {
				where = `environment "` + env + `"`
			}
			return &SettingsError{Code: CodeForbidden, message: fmt.Sprintf(
				`esr: no access to project "%s", version "%s" in %s. Ask an admin of your organisation for `+
					"access to this project and environment, or switch to an environment you may use with "+
					"`esr env use <name>`.", p, v, where)}
		case "not_found":
			return &SettingsError{Code: CodeNotFound, message: fmt.Sprintf(
				`esr: project "%s" or its version "%s" does not exist (or you may not see it). Check project and `+
					"version in the settings declaration in the code, and the organisation in `esr status`.", p, v)}
		case "version_mismatch":
			return &SettingsError{Code: CodeVersionMismatch, message: fmt.Sprintf(
				`esr: the deployment token is not for project "%s", version "%s" (or not for this environment). `+
					"Use the token of this deployment (ESR_TOKEN), or fix project and version in the settings declaration.", p, v)}
		case "server_unreachable":
			return &SettingsError{Code: CodeServerUnreachable, message: "esr: the esr agent cannot reach the env-plane server and has no values it may serve. Check the " +
				"network connection and start the app again."}
		}
	}
	detail, hint := message, "Update esr with `esr update` and try again."
	switch {
	case status == 200:
		detail = "the answer is not a valid resolve response"
	case code == "invalid_link_token":
		hint = "Check ESR_AGENT_TOKEN: the link token dies with the agent's session; run `esr link` on the host " +
			"to get the current one."
	case code == "bad_request":
		hint = "The agent did not understand the request (internal error): update esr with `esr update`."
	}
	shown := "none"
	if code != "" {
		shown = `"` + clip(code, 60) + `"`
	}
	if detail != "" {
		detail = ": " + detail
	}
	return &SettingsError{Code: CodeAgentError, message: fmt.Sprintf(
		"esr: unexpected answer from the esr agent at %s (status %d, code %s)%s. %s", a.address(), status, shown, detail, hint)}
}

// environmentOf asks the agent for its current environment, for the
// `forbidden` message.
func environmentOf(a *agent) string {
	status, body, err := a.request("GET", "/v1/status", nil, reportTimeout)
	if err != nil || status != 200 {
		return ""
	}
	var s struct {
		Environment *string `json:"environment"`
	}
	_ = json.Unmarshal(body, &s)
	if s.Environment == nil {
		return ""
	}
	return clip(*s.Environment, 100)
}

func invalidSettings(d declaration, missing []string, invalid map[string]string, userValues map[string]bool) *SettingsError {
	var plain, own, bad []string
	for _, n := range missing {
		if userValues[n] {
			own = append(own, n)
		} else {
			plain = append(plain, n)
		}
	}
	names := make([]string, 0, len(invalid))
	for n := range invalid {
		names = append(names, n)
	}
	sort.Strings(names)
	for _, n := range names {
		bad = append(bad, n+" (expected "+invalid[n]+")")
	}
	lines := []string{fmt.Sprintf(`esr: the settings of project "%s", version "%s" cannot be loaded.`, d.project, d.version)}
	if len(plain) > 0 {
		lines = append(lines, "  missing: "+strings.Join(plain, ", "))
	}
	if len(own) > 0 {
		lines = append(lines, "  missing, your own value is needed: "+strings.Join(own, ", "))
	}
	if len(bad) > 0 {
		lines = append(lines, "  invalid: "+strings.Join(bad, ", "))
	}
	if len(plain) > 0 {
		lines = append(lines, "Missing values: set them in env-plane for this project, version and environment, "+
			"or locally in .env or the process environment.")
	}
	if len(own) > 0 {
		lines = append(lines, "User-specific secrets: every user must set their own value in env-plane (or locally in .env).")
	}
	if len(bad) > 0 {
		lines = append(lines, "Invalid values: correct them where they are set (the process environment, .env or env-plane).")
	}
	if missing == nil {
		missing = []string{}
	}
	return &SettingsError{Code: CodeInvalidSettings, Missing: missing, Invalid: names, message: strings.Join(lines, "\n")}
}

type agentValue struct{ value, kind string }

// parseResolve reads a LocalResolveResponse; ok is false if it is malformed.
func parseResolve(body []byte) (values map[string]agentValue, userValues map[string]bool, ok bool) {
	var r struct {
		Values *[]*struct {
			Name  *string `json:"name"`
			Value *string `json:"value"`
			Kind  *string `json:"kind"`
		} `json:"values"`
		MissingUserValues []*string `json:"missing_user_values"`
	}
	if body == nil || json.Unmarshal(body, &r) != nil || r.Values == nil {
		return nil, nil, false
	}
	values = make(map[string]agentValue, len(*r.Values))
	for _, v := range *r.Values {
		if v == nil || v.Name == nil || v.Value == nil || v.Kind == nil {
			return nil, nil, false
		}
		values[*v.Name] = agentValue{*v.Value, *v.Kind}
	}
	userValues = make(map[string]bool, len(r.MissingUserValues))
	for _, n := range r.MissingUserValues {
		if n == nil {
			return nil, nil, false
		}
		userValues[*n] = true
	}
	return values, userValues, true
}

func (rt runtime) readDotenv(d declaration) map[string]string {
	path, set := rt.lookup("ESR_ENV_FILE")
	if !set {
		path = ".env"
		if d.hasEnvFile {
			path = d.envFile
		}
	}
	if path == "" {
		return nil
	}
	if rt.cwd != "" && !filepath.IsAbs(path) {
		path = filepath.Join(rt.cwd, path)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		if !errors.Is(err, fs.ErrNotExist) && !isNotDir(err) {
			rt.warn(".env file %s could not be read and was ignored", path)
		}
		return nil
	}
	values, invalid := parseDotenv(strings.ToValidUTF8(string(data), "\ufffd"))
	for _, n := range invalid {
		rt.warn(".env line %d is not valid and was ignored", n)
	}
	return values
}

// load returns the values in the order of d.fields.
func (rt runtime) load(d declaration) ([]any, error) {
	// 1. The agent, unless ESR_OFFLINE is exactly "1". Any failure stops here.
	var a *agent
	var agentValues map[string]agentValue
	var userValues map[string]bool
	if offline, _ := rt.lookup("ESR_OFFLINE"); offline != "1" {
		var err error
		if a, err = findAgent(rt.lookup); err != nil {
			return nil, unavailable(a, err.Error())
		}
		status, body, err := a.request("POST", "/v1/resolve", map[string]string{"project": d.project, "version": d.version}, responseTimeout)
		var ce *connectError
		if errors.As(err, &ce) {
			return nil, unavailable(a, ce.reason)
		}
		if err != nil {
			return nil, &SettingsError{Code: CodeAgentError, message: fmt.Sprintf(
				"esr: no usable answer from the esr agent at %s (status none, code none): %s. "+
					"Check `esr status`; update esr with `esr update` if this persists.", a.address(), err.Error())}
		}
		ok := false
		if status == 200 {
			agentValues, userValues, ok = parseResolve(body)
		}
		if !ok {
			return nil, agentFailure(d, a, status, body)
		}
	}

	// 2. The .env file.
	dotenv := rt.readDotenv(d)

	// 3.–5. First source that has the variable; coerce; collect every problem.
	values := make([]any, len(d.fields))
	missing := map[string]bool{}
	invalid := map[string]string{}
	overrides := map[string]string{} // variable -> "the environment" | ".env"
	for i, f := range d.fields {
		var raw, source string
		if v, ok := rt.lookup(f.variable); ok {
			raw, source = v, "the environment"
		} else if v, ok := dotenv[f.variable]; ok {
			raw, source = v, ".env"
		} else if v, ok := agentValues[f.variable]; ok {
			raw = v.value
		} else if f.hasDefault {
			values[i] = f.def
			continue
		} else {
			missing[f.variable] = true
			continue
		}
		if av, ok := agentValues[f.variable]; ok && source != "" &&
			(av.kind == "secret" || av.kind == "provider_token") && av.value != raw {
			overrides[f.variable] = source
		}
		v, ok := f.decode(raw)
		if !ok {
			invalid[f.variable] = f.typ
			continue
		}
		values[i] = v
	}
	if len(missing) > 0 || len(invalid) > 0 {
		return nil, invalidSettings(d, sortedKeys(missing), invalid, userValues)
	}

	// 6. Secret overrides: warn and report names. Never a value.
	if len(overrides) > 0 {
		names := make([]string, 0, len(overrides))
		for n := range overrides {
			names = append(names, n)
		}
		sort.Strings(names)
		for _, n := range names {
			rt.warn("secret %s is overridden by %s", n, overrides[n])
		}
		if a != nil { // best effort
			_, _, _ = a.request("POST", "/v1/overrides", map[string]any{"project": d.project, "version": d.version, "fields": names}, reportTimeout)
		}
	}
	return values, nil
}

func isNotDir(err error) bool { return errors.Is(err, syscall.ENOTDIR) }

func sortedKeys(m map[string]bool) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}
