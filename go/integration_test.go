package esr

// The library against a fake agent over a real Unix socket and over TCP with
// a link token (contracts §7.1, §7.2), plus the parts of §8 the shared
// fixtures cannot express: agent discovery, the .env location, warnings,
// messages, and the struct loader.

import (
	"bytes"
	"encoding/json"
	"errors"
	"math"
	"net"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

const serverSecret = "postgres://server-secret/db"

type av struct{ name, value, kind string }

func answer(values ...av) map[string]any {
	list := []map[string]any{}
	for _, v := range values {
		list = append(list, map[string]any{"name": v.name, "value": v.value, "kind": v.kind, "env_inject": false})
	}
	return map[string]any{"project": "shop", "version": "main", "environment": "development", "values": list, "missing_user_values": []string{}}
}

func baseAnswer() map[string]any {
	return answer(av{"DATABASE_URL", serverSecret, "secret"}, av{"DEBUG", "true", "config"}, av{"WORKERS", "8", "config"})
}

type base struct {
	DatabaseURL string
	Debug       bool `esr:"default=false"`
	Workers     int  `esr:",default=2"`
}

type env map[string]string

// loadInto loads with a map as environment; the .env file is off unless the
// map says otherwise.
func loadInto(t *testing.T, dst any, e env, cwd string, opts ...Option) (string, error) {
	t.Helper()
	environ := map[string]string{}
	for k, v := range e {
		environ[k] = v
	}
	if _, ok := environ["ESR_ENV_FILE"]; !ok && cwd == "" {
		environ["ESR_ENV_FILE"] = ""
	}
	var stderr bytes.Buffer
	opts = append([]Option{Project("shop"), Version("main")}, opts...)
	err := loadStruct(testRuntime(environ, &stderr, cwd), dst, opts...)
	return stderr.String(), err
}

func mustFail(t *testing.T, e env, code string, contains ...string) string {
	t.Helper()
	var s base
	_, err := loadInto(t, &s, e, "")
	var se *SettingsError
	if !errors.As(err, &se) || se.Code != code {
		t.Fatalf("want SettingsError %s, got %v", code, err)
	}
	if s != (base{}) {
		t.Errorf("the struct was touched on failure: %+v", s)
	}
	msg := se.Error()
	for _, c := range append(contains, "esr: ") {
		if !strings.Contains(msg, c) {
			t.Errorf("message must contain %q: %s", c, msg)
		}
	}
	if strings.Contains(msg, serverSecret) {
		t.Errorf("message contains a value: %s", msg)
	}
	return msg
}

func TestUnixSocket(t *testing.T) {
	sock := filepath.Join(shortTempDir(t), "agent.sock")
	fake := newFakeAgent(t, 200, baseAnswer())
	fake.listenUnix(sock)
	var s base
	stderr, err := loadInto(t, &s, env{"ESR_AGENT_SOCK": sock}, "")
	if err != nil || s != (base{serverSecret, true, 8}) || stderr != "" {
		t.Fatalf("got %+v, %v, stderr %q", s, err, stderr)
	}
	if len(fake.requests) != 1 {
		t.Fatalf("got %d requests", len(fake.requests))
	}
	r := fake.requests[0]
	if r.Transport != "unix" || r.Method != "POST" || r.Path != "/v1/resolve" || r.Host != "esr-agent" ||
		r.ContentType != "application/json" || r.HasAuthorization || string(r.Body) != `{"project":"shop","version":"main"}` {
		t.Errorf("request: %+v body %s", r, r.Body)
	}
}

func TestDefaultSocketInHome(t *testing.T) {
	home := shortTempDir(t)
	fake := newFakeAgent(t, 200, baseAnswer())
	fake.listenUnix(filepath.Join(home, ".esr", "agent.sock"))
	var s base
	if _, err := loadInto(t, &s, env{"HOME": home}, ""); err != nil || s.Workers != 8 {
		t.Fatalf("got %+v, %v", s, err)
	}
}

func TestTCPWithLinkToken(t *testing.T) {
	fake := newFakeAgent(t, 200, baseAnswer())
	url := fake.listenTCP("esrl_good")
	var s base
	stderr, err := loadInto(t, &s, env{"ESR_AGENT_URL": url + "/", "ESR_AGENT_TOKEN": "esrl_good", "DATABASE_URL": "local"}, "")
	if err != nil || s.DatabaseURL != "local" {
		t.Fatalf("got %+v, %v", s, err)
	}
	if stderr != "esr: warning: secret DATABASE_URL is overridden by the environment\n" {
		t.Errorf("stderr: %q", stderr)
	}
	if len(fake.requests) != 2 {
		t.Fatalf("got %d requests", len(fake.requests))
	}
	resolve, report := fake.requests[0], fake.requests[1]
	if resolve.Transport != "tcp" || resolve.Path != "/v1/resolve" || resolve.Authorization != "Bearer esrl_good" || "http://"+resolve.Host != url {
		t.Errorf("resolve: %+v", resolve)
	}
	if report.Path != "/v1/overrides" || report.Authorization != "Bearer esrl_good" ||
		string(report.Body) != `{"fields":["DATABASE_URL"],"project":"shop","version":"main"}` {
		t.Errorf("report: %+v body %s", report, report.Body)
	}
}

func TestTCPWrongOrMissingToken(t *testing.T) {
	fake := newFakeAgent(t, 200, baseAnswer())
	url := fake.listenTCP("esrl_good")
	for _, e := range []env{{"ESR_AGENT_TOKEN": "esrl_bad"}, {}, {"ESR_AGENT_TOKEN": ""}} {
		e["ESR_AGENT_URL"] = url
		msg := mustFail(t, e, CodeAgentError, "status 401", `code "invalid_link_token"`, "ESR_AGENT_TOKEN", "`esr link`")
		if strings.Contains(msg, "esrl_bad") {
			t.Errorf("message contains the token: %s", msg)
		}
	}
}

func TestAgentDiscoveryOrder(t *testing.T) {
	home := shortTempDir(t)
	sock := filepath.Join(home, "x.sock")
	a, b, c := newFakeAgent(t, 200, baseAnswer()), newFakeAgent(t, 200, baseAnswer()), newFakeAgent(t, 200, baseAnswer())
	a.listenUnix(sock)
	url := b.listenTCP("esrl_test")
	c.listenUnix(filepath.Join(home, ".esr", "agent.sock"))
	counts := func() [3]int {
		return [3]int{len(a.of("/v1/resolve")), len(b.of("/v1/resolve")), len(c.of("/v1/resolve"))}
	}
	var s base
	// ESR_AGENT_SOCK wins over ESR_AGENT_URL.
	if _, err := loadInto(t, &s, env{"HOME": home, "ESR_AGENT_SOCK": sock, "ESR_AGENT_URL": url, "ESR_AGENT_TOKEN": "esrl_test"}, ""); err != nil {
		t.Fatal(err)
	}
	// ESR_AGENT_URL wins over the default socket; an empty ESR_AGENT_SOCK is unset.
	if _, err := loadInto(t, &s, env{"HOME": home, "ESR_AGENT_SOCK": "", "ESR_AGENT_URL": url, "ESR_AGENT_TOKEN": "esrl_test"}, ""); err != nil {
		t.Fatal(err)
	}
	if got := counts(); got != [3]int{1, 1, 0} {
		t.Fatalf("requests: %v", got)
	}
	if _, err := loadInto(t, &s, env{"HOME": home, "ESR_AGENT_SOCK": "", "ESR_AGENT_URL": ""}, ""); err != nil {
		t.Fatal(err)
	}
	if got := counts(); got != [3]int{1, 1, 1} {
		t.Fatalf("requests: %v", got)
	}
}

func TestNoAgent(t *testing.T) {
	sock := filepath.Join(shortTempDir(t), "agent.sock")
	mustFail(t, env{"ESR_AGENT_SOCK": sock}, CodeAgentUnavailable, "`esr login`", "esr run -- ", sock, "ESR_OFFLINE=1")
	// A socket file nobody listens on.
	l, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	l.(*net.UnixListener).SetUnlinkOnClose(false)
	l.Close()
	mustFail(t, env{"ESR_AGENT_SOCK": sock}, CodeAgentUnavailable, "`esr login`")

	// TCP: a port nobody listens on.
	tl, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := tl.Addr().String()
	tl.Close()
	msg := mustFail(t, env{"ESR_AGENT_URL": "http://" + addr, "ESR_AGENT_TOKEN": "esrl_secret_token"}, CodeAgentUnavailable, "`esr login`", "`esr link`")
	if strings.Contains(msg, "esrl_secret_token") {
		t.Errorf("message contains the token: %s", msg)
	}
	for _, bad := range []string{"https://host:7377", "host:7377", "http://", "http://host:port", "ftp://host"} {
		mustFail(t, env{"ESR_AGENT_URL": bad}, CodeAgentUnavailable, "ESR_AGENT_URL")
	}
}

func TestBrokenAnswers(t *testing.T) {
	for _, raw := range []string{"", "hello\r\n\r\n", "HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{"} {
		sock := filepath.Join(shortTempDir(t), "agent.sock")
		fake := newFakeAgent(t, 200, nil)
		fake.raw = &raw
		fake.listenUnix(sock)
		mustFail(t, env{"ESR_AGENT_SOCK": sock}, CodeAgentError, "status none")
	}
	for raw, want := range map[string][]string{
		"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nnope":                  {"status 200"},
		"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 11\r\nConnection: close\r\n\r\n<html></h1>": {"status 502", "code none"},
	} {
		sock := filepath.Join(shortTempDir(t), "agent.sock")
		fake := newFakeAgent(t, 200, nil)
		fake.raw = &raw
		fake.listenUnix(sock)
		mustFail(t, env{"ESR_AGENT_SOCK": sock}, CodeAgentError, want...)
	}
}

func TestForbiddenNamesTheEnvironment(t *testing.T) {
	sock := filepath.Join(shortTempDir(t), "agent.sock")
	fake := newFakeAgent(t, 403, map[string]any{"error": map[string]string{"code": "forbidden", "message": "forbidden"}})
	fake.environment = "staging"
	fake.listenUnix(sock)
	mustFail(t, env{"ESR_AGENT_SOCK": sock}, CodeForbidden, `project "shop"`, `version "main"`, `environment "staging"`, "admin")
}

func TestAgentMessagesAreBoundedAndSingleLine(t *testing.T) {
	sock := filepath.Join(shortTempDir(t), "agent.sock")
	fake := newFakeAgent(t, 500, map[string]any{"error": map[string]string{"code": "internal", "message": "boom\n" + strings.Repeat("x", 5000)}})
	fake.listenUnix(sock)
	msg := mustFail(t, env{"ESR_AGENT_SOCK": sock}, CodeAgentError, `status 500, code "internal"`)
	if len(msg) > 600 || strings.Contains(msg, "\n") {
		t.Errorf("message not bounded: %d bytes", len(msg))
	}
}

func TestOverrideWarningAndReportHaveNamesOnly(t *testing.T) {
	dir := shortTempDir(t)
	sock := filepath.Join(dir, "agent.sock")
	fake := newFakeAgent(t, 200, answer(av{"DATABASE_URL", serverSecret, "secret"}, av{"API_KEY", "esrp_token.value", "provider_token"}, av{"DEBUG", "true", "config"}))
	fake.listenUnix(sock)
	envFile := filepath.Join(dir, "my.env")
	if err := os.WriteFile(envFile, []byte("DATABASE_URL=postgres://local-override/db\nDEBUG=false\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	var s struct {
		DatabaseURL string
		APIKey      string
		Debug       bool
	}
	stderr, err := loadInto(t, &s, env{"ESR_AGENT_SOCK": sock, "ESR_ENV_FILE": envFile, "API_KEY": "sk-real-key"}, "")
	if err != nil || s.DatabaseURL != "postgres://local-override/db" || s.APIKey != "sk-real-key" || s.Debug {
		t.Fatalf("got %+v, %v", s, err)
	}
	if stderr != "esr: warning: secret API_KEY is overridden by the environment\nesr: warning: secret DATABASE_URL is overridden by .env\n" {
		t.Errorf("stderr: %q", stderr)
	}
	reports := fake.of("/v1/overrides")
	if len(reports) != 1 || string(reports[0].Body) != `{"fields":["API_KEY","DATABASE_URL"],"project":"shop","version":"main"}` {
		t.Fatalf("reports: %+v", reports)
	}
	all := stderr
	for _, r := range fake.requests {
		all += string(r.Body)
	}
	for _, v := range []string{serverSecret, "local-override", "sk-real-key", "esrp_token.value"} {
		if strings.Contains(all, v) {
			t.Errorf("a value leaked: %s", v)
		}
	}
}

func TestFailingReportIsIgnored(t *testing.T) {
	sock := filepath.Join(shortTempDir(t), "agent.sock")
	fake := newFakeAgent(t, 200, baseAnswer())
	fake.overridesStatus = 500
	fake.listenUnix(sock)
	var s base
	if _, err := loadInto(t, &s, env{"ESR_AGENT_SOCK": sock, "DATABASE_URL": "x"}, ""); err != nil || s.DatabaseURL != "x" {
		t.Fatalf("got %+v, %v", s, err)
	}
	if len(fake.of("/v1/overrides")) != 1 {
		t.Error("no report was sent")
	}
}

func TestHangingReportIsGivenUpAfterTwoSeconds(t *testing.T) {
	sock := filepath.Join(shortTempDir(t), "agent.sock")
	fake := newFakeAgent(t, 200, baseAnswer())
	fake.overridesStatus = 0
	fake.listenUnix(sock)
	var s base
	start := time.Now()
	if _, err := loadInto(t, &s, env{"ESR_AGENT_SOCK": sock, "DATABASE_URL": "x"}, ""); err != nil || s.DatabaseURL != "x" {
		t.Fatalf("got %+v, %v", s, err)
	}
	if d := time.Since(start); d < 1500*time.Millisecond || d > 8*time.Second {
		t.Errorf("took %v", d)
	}
	if len(fake.of("/v1/overrides")) != 1 {
		t.Error("no report was sent")
	}
}

func TestDotenvFile(t *testing.T) {
	dir := shortTempDir(t)
	sock := filepath.Join(dir, "agent.sock")
	newFakeAgent(t, 200, baseAnswer()).listenUnix(sock)
	write := func(name, text string) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	workers := func(e env, cwd string, opts ...Option) (int, string) {
		t.Helper()
		e["ESR_AGENT_SOCK"] = sock
		var s base
		stderr, err := loadInto(t, &s, e, cwd, opts...)
		if err != nil {
			t.Fatal(err)
		}
		return s.Workers, stderr
	}
	check := func(what string, got, want int) {
		t.Helper()
		if got != want {
			t.Errorf("%s: workers = %d, want %d", what, got, want)
		}
	}
	write(".env", "WORKERS=3\n")
	write("other.env", "WORKERS=4\n")
	write("third.env", "WORKERS=5\n")
	sub := filepath.Join(dir, "sub")
	if err := os.Mkdir(sub, 0o700); err != nil {
		t.Fatal(err)
	}
	n, _ := workers(env{}, dir)
	check(".env in the working directory", n, 3)
	n, _ = workers(env{}, sub)
	check("parent directories are not searched", n, 8)
	n, _ = workers(env{}, dir, EnvFile("other.env"))
	check("declared path", n, 4)
	n, _ = workers(env{"ESR_ENV_FILE": filepath.Join(dir, "third.env")}, dir, EnvFile("other.env"))
	check("ESR_ENV_FILE wins", n, 5)
	n, _ = workers(env{"ESR_ENV_FILE": ""}, dir, EnvFile("other.env"))
	check("empty ESR_ENV_FILE disables the file", n, 8)
	n, _ = workers(env{}, dir, EnvFile(""))
	check("empty declared path disables the file", n, 8)
	n, stderr := workers(env{"ESR_ENV_FILE": "missing.env"}, dir)
	check("a missing file is fine", n, 8)
	if stderr != "" {
		t.Errorf("stderr: %q", stderr)
	}

	write(".env", "WORKERS=3\nthis is bad secret-text\n\nX=\"unterminated secret-text\n")
	n, stderr = workers(env{}, dir)
	check("invalid lines are skipped", n, 3)
	if stderr != "esr: warning: .env line 2 is not valid and was ignored\nesr: warning: .env line 4 is not valid and was ignored\n" {
		t.Errorf("stderr: %q", stderr)
	}

	write(".env", "\xef\xbb\xbfWORKERS=6\r\nDATABASE_URL=a\xffb\r\n")
	var s base
	if _, err := loadInto(t, &s, env{"ESR_AGENT_SOCK": sock}, dir); err != nil || s.Workers != 6 || s.DatabaseURL != "a\ufffdb" {
		t.Errorf("BOM, CRLF, invalid UTF-8: %+v, %v", s, err)
	}

	n, stderr = workers(env{}, sub, EnvFile(".")) // a directory
	check("an unreadable file is ignored", n, 8)
	if !strings.Contains(stderr, "esr: warning: .env file") || !strings.Contains(stderr, "could not be read and was ignored") {
		t.Errorf("stderr: %q", stderr)
	}
}

func TestInvalidSettingsListsEverything(t *testing.T) {
	sock := filepath.Join(shortTempDir(t), "agent.sock")
	body := answer(av{"WORKERS", "many-secret-workers", "secret"}, av{"TINY", "300", "config"})
	body["missing_user_values"] = []string{"STRIPE_KEY"}
	newFakeAgent(t, 200, body).listenUnix(sock)
	var s struct {
		Workers   int
		StripeKey string
		Zeta      string
		Alpha     string
		Debug     bool
		Tiny      int8
	}
	_, err := loadInto(t, &s, env{"ESR_AGENT_SOCK": sock, "DEBUG": "maybe-secret"}, "")
	var se *SettingsError
	if !errors.As(err, &se) || se.Code != CodeInvalidSettings {
		t.Fatalf("got %v", err)
	}
	if !reflect.DeepEqual(se.Missing, []string{"ALPHA", "STRIPE_KEY", "ZETA"}) || !reflect.DeepEqual(se.Invalid, []string{"DEBUG", "TINY", "WORKERS"}) {
		t.Errorf("missing %v invalid %v", se.Missing, se.Invalid)
	}
	msg := se.Error()
	for _, want := range []string{"missing: ALPHA, ZETA", "your own value is needed: STRIPE_KEY",
		"invalid: DEBUG (expected bool), TINY (expected int), WORKERS (expected int)", `project "shop", version "main"`} {
		if !strings.Contains(msg, want) {
			t.Errorf("message must contain %q: %s", want, msg)
		}
	}
	if strings.Contains(msg, "many-secret-workers") || strings.Contains(msg, "maybe-secret") {
		t.Errorf("message contains a value: %s", msg)
	}
}

func TestOfflineNeverConnects(t *testing.T) {
	sock := filepath.Join(shortTempDir(t), "agent.sock")
	fake := newFakeAgent(t, 200, baseAnswer())
	fake.listenUnix(sock)
	var s base
	if _, err := loadInto(t, &s, env{"ESR_AGENT_SOCK": sock, "ESR_OFFLINE": "1", "DATABASE_URL": "sqlite://"}, ""); err != nil || s != (base{"sqlite://", false, 2}) {
		t.Fatalf("got %+v, %v", s, err)
	}
	if len(fake.requests) != 0 {
		t.Errorf("the agent was contacted")
	}
}

// ---- the struct loader

type Common struct {
	LogLevel string `esr:",default=info"`
}

type Limits struct {
	Burst int `json:"burst"`
}

type Level string

func TestStructLoader(t *testing.T) {
	sock := filepath.Join(shortTempDir(t), "agent.sock")
	newFakeAgent(t, 200, answer(
		av{"DATABASE_URL", serverSecret, "secret"}, av{"DEBUG", "yes", "config"}, av{"HOSTS", "a, b", "config"},
		av{"SERVICE_TOKEN", "tok", "secret"}, av{"FLAGS", `{"beta": true}`, "config"}, av{"RATIO", "0.5", "config"},
		av{"PORTS", "[80, \"443\"]", "config"}, av{"LIMITS", `{"burst": 7}`, "config"}, av{"RAW", ` [1, 2] `, "config"},
		av{"MY_API_KEY", "k", "secret"}, av{"S3_BUCKET", "b", "config"}, av{"LEVEL", "high", "config"},
		av{"WEIGHTS", "1,2.5", "config"}, av{"SWITCHES", "on,off", "config"}, av{"MAX_INT", "9223372036854775807", "config"},
		av{"MIN_INT", "-9223372036854775808", "config"}, av{"ANY", `{"a": [1]}`, "config"},
	)).listenUnix(sock)
	type Settings struct {
		Common
		DatabaseURL string
		Debug       bool `esr:"default=false"`
		Hosts       []string
		Token       string `esr:"SERVICE_TOKEN"`
		Flags       map[string]bool
		Ratio       *float64
		Absent      *int
		Retries     int       `esr:"HTTP_RETRIES,default=3"`
		Tags        []string  `esr:",default=x,y"`
		Empty       []int     `esr:",default="`
		Ports       []int32   `esr:""`
		Weights     []float32 `esr:""`
		Switches    []bool
		Limits      Limits
		NoLimits    *Limits `esr:",default=null"`
		Raw         json.RawMessage
		Any         any
		MyAPIKey    string
		S3Bucket    string
		Level       Level
		MaxInt      int64
		MinInt      int64
		Skipped     string `esr:"-"`
		unexported  string
	}
	var s Settings
	s.Skipped = "kept"
	if _, err := loadInto(t, &s, env{"ESR_AGENT_SOCK": sock}, ""); err != nil {
		t.Fatal(err)
	}
	ratio := 0.5
	want := Settings{Common: Common{"info"}, DatabaseURL: serverSecret, Debug: true, Hosts: []string{"a", "b"}, Token: "tok",
		Flags: map[string]bool{"beta": true}, Ratio: &ratio, Retries: 3, Tags: []string{"x", "y"}, Empty: []int{},
		Ports: []int32{80, 443}, Weights: []float32{1, 2.5}, Switches: []bool{true, false}, Limits: Limits{7},
		Raw: json.RawMessage(`[1, 2]`), Any: map[string]any{"a": []any{1.0}}, MyAPIKey: "k", S3Bucket: "b", Level: "high",
		MaxInt: math.MaxInt64, MinInt: math.MinInt64, Skipped: "kept"}
	if !reflect.DeepEqual(s, want) {
		t.Errorf("got  %+v\nwant %+v", s, want)
	}
	_ = s.unexported
}

func TestDeclarationErrors(t *testing.T) {
	rt := testRuntime(map[string]string{"ESR_OFFLINE": "1"}, &bytes.Buffer{}, "")
	var ok struct{ A string }
	cases := map[string]error{
		"no project":    loadStruct(rt, &ok, Version("main")),
		"no version":    loadStruct(rt, &ok, Project("shop")),
		"not a pointer": loadStruct(rt, ok, Project("shop"), Version("main")),
		"nil":           loadStruct(rt, nil, Project("shop"), Version("main")),
		"not a struct":  loadStruct(rt, new(int), Project("shop"), Version("main")),
		"bad default": loadStruct(rt, &struct {
			A int `esr:",default=secretish"`
		}{}, Project("shop"), Version("main")),
		"undecodable":     loadStruct(rt, &struct{ A struct{ B chan int } }{}, Project("shop"), Version("main")),
		"unsigned":        loadStruct(rt, &struct{ A uint }{}, Project("shop"), Version("main")),
		"bytes":           loadStruct(rt, &struct{ A []byte }{}, Project("shop"), Version("main")),
		"func":            loadStruct(rt, &struct{ A func() }{}, Project("shop"), Version("main")),
		"time.Duration":   loadStruct(rt, &struct{ A time.Duration }{}, Project("shop"), Version("main")),
		"[]time.Duration": loadStruct(rt, &struct{ A []time.Duration }{}, Project("shop"), Version("main")),
	}
	for name, err := range cases {
		if name == "undecodable" { // a struct with an undecodable member is a JSON field; it fails at load, not at declaration
			var se *SettingsError
			if !errors.As(err, &se) || se.Code != CodeInvalidSettings {
				t.Errorf("%s: got %v", name, err)
			}
			continue
		}
		if !errors.Is(err, ErrDeclaration) {
			t.Errorf("%s: want a declaration error, got %v", name, err)
		}
		if err != nil && strings.Contains(err.Error(), "secretish") {
			t.Errorf("%s: the message contains the default: %v", name, err)
		}
	}
}

func TestIntRangeOfTheFieldType(t *testing.T) {
	// int64 limits load (the TypeScript library stops at ±(2^53−1)); narrower fields reject what does not fit.
	rt := testRuntime(map[string]string{"ESR_OFFLINE": "1", "A": "128", "B": "1e39", "C": "9223372036854775808"}, &bytes.Buffer{}, "")
	var s struct {
		A int8
		B float32
		C int64
	}
	err := loadStruct(rt, &s, Project("shop"), Version("main"))
	var se *SettingsError
	if !errors.As(err, &se) || !reflect.DeepEqual(se.Invalid, []string{"A", "B", "C"}) {
		t.Fatalf("got %v", err)
	}
}

func TestPublicLoadUsesTheProcess(t *testing.T) {
	dir := shortTempDir(t)
	sock := filepath.Join(dir, "agent.sock")
	newFakeAgent(t, 200, baseAnswer()).listenUnix(sock)
	t.Setenv("ESR_AGENT_SOCK", sock)
	t.Setenv("ESR_ENV_FILE", "")
	t.Setenv("WORKERS", "5")
	var s base
	if err := Load(&s, Project("shop"), Version("main")); err != nil || s != (base{serverSecret, true, 5}) {
		t.Fatalf("got %+v, %v", s, err)
	}
}
