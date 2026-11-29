package esr

// Runs every case of every fixture file in sdk/conformance (contracts §8.6).

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func fixtureDir() string {
	if d := os.Getenv("ESR_CONFORMANCE_DIR"); d != "" {
		return d
	}
	return filepath.Join("..", "conformance")
}

func readCases[T any](t *testing.T, suite string) []T {
	t.Helper()
	files, _ := filepath.Glob(filepath.Join(fixtureDir(), suite, "*.json"))
	if len(files) == 0 {
		t.Fatalf("no fixture files in %s/%s", fixtureDir(), suite)
	}
	var all []T
	for _, file := range files {
		data, err := os.ReadFile(file)
		if err != nil {
			t.Fatal(err)
		}
		var cases []T
		if err := json.Unmarshal(data, &cases); err != nil {
			t.Fatalf("%s: %v", file, err)
		}
		all = append(all, cases...)
	}
	if len(all) == 0 {
		t.Fatalf("no cases in suite %s", suite)
	}
	return all
}

// viaJSON normalises a value to what encoding/json decodes into an any.
func viaJSON(t *testing.T, v any) any {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	var out any
	if err := json.Unmarshal(b, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

// canonical reports whether v has the canonical Go type of the contract type.
func canonical(typ string, v any) bool {
	switch typ {
	case typeStr:
		_, ok := v.(string)
		return ok
	case typeInt:
		_, ok := v.(int64)
		return ok
	case typeFloat:
		_, ok := v.(float64)
		return ok
	case typeBool:
		_, ok := v.(bool)
		return ok
	case typeListStr:
		x, ok := v.([]string)
		return ok && x != nil
	case typeListInt:
		x, ok := v.([]int64)
		return ok && x != nil
	case typeListFloat:
		x, ok := v.([]float64)
		return ok && x != nil
	case typeListBool:
		x, ok := v.([]bool)
		return ok && x != nil
	}
	return typ == typeJSON
}

func TestConformanceDotenv(t *testing.T) {
	type tc struct {
		Name   string
		Input  string
		Expect struct {
			Values       map[string]string
			InvalidLines []int `json:"invalid_lines"`
		}
	}
	for _, c := range readCases[tc](t, "dotenv") {
		values, invalid := parseDotenv(c.Input)
		if !reflect.DeepEqual(values, c.Expect.Values) || !reflect.DeepEqual(invalid, c.Expect.InvalidLines) {
			t.Errorf("%s: got %q %v, want %q %v", c.Name, values, invalid, c.Expect.Values, c.Expect.InvalidLines)
		}
	}
}

func TestConformanceCoerce(t *testing.T) {
	type tc struct {
		Name, Type, Input string
		Expect            map[string]json.RawMessage
	}
	for _, c := range readCases[tc](t, "coerce") {
		got, ok := coerce(c.Type, c.Input)
		if raw, isErr := c.Expect["error"]; isErr {
			if string(raw) != `"invalid"` || ok {
				t.Errorf("%s: expected invalid, got %#v", c.Name, got)
			}
			continue
		}
		if !ok {
			t.Errorf("%s: unexpectedly invalid", c.Name)
			continue
		}
		var want any
		if err := json.Unmarshal(c.Expect["value"], &want); err != nil {
			t.Fatal(err)
		}
		if !canonical(c.Type, got) || !reflect.DeepEqual(viaJSON(t, got), want) {
			t.Errorf("%s: got %#v, want %#v", c.Name, got, want)
		}
	}
}

func TestConformanceNames(t *testing.T) {
	type tc struct{ Field, Variable string }
	for _, c := range readCases[tc](t, "names") {
		if got := variableName(c.Field); got != c.Variable {
			t.Errorf("%q: got %q, want %q", c.Field, got, c.Variable)
		}
	}
}

type settingsCase struct {
	Name        string
	Declaration struct {
		Project, Version string
		Fields           []map[string]json.RawMessage // name, type, variable?, default? (present = optional, also null)
	}
	Environ map[string]string
	Dotenv  *string
	Agent   *struct {
		Status int
		Body   json.RawMessage
	}
	Expect struct {
		Values          map[string]any
		SecretOverrides []string `json:"secret_overrides"`
		Error           *struct {
			Code             string
			Missing, Invalid []string
		}
		AgentRequests int `json:"agent_requests"`
	}
}

func TestConformanceSettings(t *testing.T) {
	for _, c := range readCases[settingsCase](t, "settings") {
		t.Run(c.Name, func(t *testing.T) { runSettingsCase(t, c) })
	}
}

func runSettingsCase(t *testing.T, c settingsCase) {
	dir := shortTempDir(t)
	sock := filepath.Join(dir, "agent.sock")
	var fake *fakeAgent
	if c.Agent != nil {
		var body any
		if err := json.Unmarshal(c.Agent.Body, &body); err != nil {
			t.Fatal(err)
		}
		fake = newFakeAgent(t, c.Agent.Status, body)
		fake.listenUnix(sock)
	}
	environ := map[string]string{}
	for k, v := range c.Environ {
		environ[k] = v
	}
	environ["ESR_AGENT_SOCK"] = sock
	environ["ESR_ENV_FILE"] = filepath.Join(dir, ".env")
	if c.Dotenv != nil {
		if err := os.WriteFile(environ["ESR_ENV_FILE"], []byte(*c.Dotenv), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	d := declaration{project: c.Declaration.Project, version: c.Declaration.Version}
	for _, f := range c.Declaration.Fields {
		var spec fieldSpec
		for key, dst := range map[string]*string{"name": &spec.name, "type": &spec.typ, "variable": &spec.variable} {
			if raw, ok := f[key]; ok {
				if err := json.Unmarshal(raw, dst); err != nil {
					t.Fatal(err)
				}
			}
		}
		typ := spec.typ
		spec.decode = func(raw string) (any, bool) { return coerce(typ, raw) }
		if spec.variable == "" {
			spec.variable = variableName(spec.name)
		}
		if raw, ok := f["default"]; ok {
			spec.hasDefault = true
			if err := json.Unmarshal(raw, &spec.def); err != nil {
				t.Fatal(err)
			}
		}
		d.fields = append(d.fields, spec)
	}
	var stderr bytes.Buffer
	values, err := testRuntime(environ, &stderr, "").load(d)

	var resolves, reports []recorded
	if fake != nil {
		resolves, reports = fake.of("/v1/resolve"), fake.of("/v1/overrides")
	}
	var warnings []string
	for _, line := range strings.Split(stderr.String(), "\n") {
		if strings.HasPrefix(line, "esr: warning: secret ") {
			warnings = append(warnings, line)
		}
	}
	if len(resolves) != c.Expect.AgentRequests {
		t.Fatalf("agent got %d resolve requests, want %d", len(resolves), c.Expect.AgentRequests)
	}
	for _, r := range resolves {
		var body map[string]any
		_ = json.Unmarshal(r.Body, &body)
		if r.Method != "POST" || r.Host != "esr-agent" || !reflect.DeepEqual(body, map[string]any{"project": d.project, "version": d.version}) {
			t.Errorf("resolve request: %s host %q body %s", r.Method, r.Host, r.Body)
		}
	}

	if want := c.Expect.Error; want != nil {
		var se *SettingsError
		if !errors.As(err, &se) {
			t.Fatalf("expected a SettingsError %s, got %v", want.Code, err)
		}
		if se.Code != want.Code || !sameNames(se.Missing, want.Missing) || !sameNames(se.Invalid, want.Invalid) {
			t.Errorf("got %s missing=%v invalid=%v, want %s missing=%v invalid=%v", se.Code, se.Missing, se.Invalid, want.Code, want.Missing, want.Invalid)
		}
		if len(warnings) != 0 || len(reports) != 0 {
			t.Errorf("no override warning or report expected on failure: %v, %d reports", warnings, len(reports))
		}
		checkMessage(t, c, se)
		return
	}
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if len(values) != len(c.Expect.Values) {
		t.Fatalf("got %d values, want %d", len(values), len(c.Expect.Values))
	}
	for i, f := range d.fields {
		want, ok := c.Expect.Values[f.name]
		if !ok {
			t.Errorf("unexpected field %s", f.name)
			continue
		}
		// A default is delivered as declared; anything else has the canonical type.
		if !reflect.DeepEqual(viaJSON(t, values[i]), want) || (!canonical(f.typ, values[i]) && !reflect.DeepEqual(values[i], f.def)) {
			t.Errorf("field %s: got %#v, want %#v", f.name, values[i], want)
		}
	}
	// One warning per overridden secret, naming its source, and one report with the names.
	var dotenvValues map[string]string
	if c.Dotenv != nil {
		dotenvValues, _ = parseDotenv(*c.Dotenv)
	}
	var wantWarnings []string
	for _, name := range c.Expect.SecretOverrides {
		source := ".env"
		if _, ok := c.Environ[name]; ok {
			source = "the environment"
		} else if _, ok := dotenvValues[name]; !ok {
			t.Errorf("fixture: override %s has no local source", name)
		}
		wantWarnings = append(wantWarnings, "esr: warning: secret "+name+" is overridden by "+source)
	}
	if !sameNames(warnings, wantWarnings) {
		t.Errorf("warnings: got %q, want %q", warnings, wantWarnings)
	}
	if len(c.Expect.SecretOverrides) == 0 {
		if len(reports) != 0 {
			t.Errorf("unexpected override report: %s", reports[0].Body)
		}
		return
	}
	if len(reports) != 1 {
		t.Fatalf("got %d override reports, want 1", len(reports))
	}
	var report any
	_ = json.Unmarshal(reports[0].Body, &report)
	wantReport := viaJSON(t, map[string]any{"project": d.project, "version": d.version, "fields": c.Expect.SecretOverrides})
	if !reflect.DeepEqual(report, wantReport) {
		t.Errorf("override report: got %s", reports[0].Body)
	}
}

func sameNames(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

// checkMessage checks §8.5 "message must contain", and that no value leaks.
func checkMessage(t *testing.T, c settingsCase, e *SettingsError) {
	t.Helper()
	msg := e.Error()
	must := func(parts ...string) {
		t.Helper()
		for _, p := range parts {
			if !strings.Contains(msg, p) {
				t.Errorf("message of %s must contain %q: %s", e.Code, p, msg)
			}
		}
	}
	project, version := `"`+c.Declaration.Project+`"`, `"`+c.Declaration.Version+`"`
	var body struct {
		Error *struct {
			Code any `json:"code"`
		} `json:"error"`
		Values []struct {
			Value any `json:"value"`
		} `json:"values"`
		MissingUserValues []any `json:"missing_user_values"`
	}
	if c.Agent != nil {
		_ = json.Unmarshal(c.Agent.Body, &body)
	}
	switch e.Code {
	case CodeAgentUnavailable, CodeNotSignedIn:
		if !strings.Contains(strings.ToLower(msg), "run `esr login`") {
			t.Errorf("message must say to run `esr login`: %s", msg)
		}
	case CodeForbidden:
		must(project, version, `environment "development"`) // the fake agent's /v1/status
	case CodeNotFound, CodeVersionMismatch:
		must(project, version)
	case CodeAgentError:
		must("status "+strings.TrimSpace(strings.Split(jsonNumber(c.Agent.Status), ".")[0]), "code")
		if code, ok := codeOf(body.Error); ok && c.Agent.Status != 200 {
			must(`code "` + code + `"`)
		}
	case CodeInvalidSettings:
		must(e.Missing...)
		must(e.Invalid...)
		own := false
		if c.Environ["ESR_OFFLINE"] != "1" {
			for _, n := range body.MissingUserValues {
				for _, m := range e.Missing {
					own = own || n == m
				}
			}
		}
		if strings.Contains(msg, "your own value") != own {
			t.Errorf("'your own value' hint: want %v: %s", own, msg)
		}
	}
	secrets := []string{}
	for _, v := range body.Values {
		if s, ok := v.Value.(string); ok {
			secrets = append(secrets, s)
		}
	}
	for _, v := range c.Environ {
		secrets = append(secrets, v)
	}
	for _, s := range secrets {
		if len(s) >= 5 && s != c.Declaration.Project && s != c.Declaration.Version && !strings.HasSuffix(s, ".sock") && strings.Contains(msg, s) {
			t.Errorf("message contains a value: %s", msg)
		}
	}
}

func codeOf(e *struct {
	Code any `json:"code"`
}) (string, bool) {
	if e == nil {
		return "", false
	}
	s, ok := e.Code.(string)
	return s, ok
}

func jsonNumber(n int) string {
	b, _ := json.Marshal(n)
	return string(b)
}
