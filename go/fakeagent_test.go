package esr

// An in-process fake agent speaking the library side of the local channel
// (contracts §7.1, §7.2) over a real Unix socket and over TCP with a link
// token. Same behaviour as sdk/testing/fake_agent.py.

import (
	"bytes"
	"crypto/subtle"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"testing"
)

type recorded struct {
	Transport, Method, Path, Host, Authorization, ContentType string
	HasAuthorization                                          bool
	Body                                                      []byte
}

type fakeAgent struct {
	t *testing.T
	// answer to POST /v1/resolve
	status int
	body   any
	// raw, if set, is written instead of an HTTP answer to /v1/resolve
	raw             *string
	environment     string
	overridesStatus int
	token           string

	mu       sync.Mutex
	requests []recorded
	closing  chan struct{}
}

func newFakeAgent(t *testing.T, status int, body any) *fakeAgent {
	f := &fakeAgent{t: t, status: status, body: body, environment: "development", overridesStatus: 204, closing: make(chan struct{})}
	t.Cleanup(func() { close(f.closing) })
	return f
}

func (f *fakeAgent) of(path string) []recorded {
	f.mu.Lock()
	defer f.mu.Unlock()
	var out []recorded
	for _, r := range f.requests {
		if r.Path == path {
			out = append(out, r)
		}
	}
	return out
}

func (f *fakeAgent) listenUnix(path string) {
	f.t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		f.t.Fatal(err)
	}
	l, err := net.Listen("unix", path)
	if err != nil {
		f.t.Fatal(err)
	}
	f.serve(l, "unix")
}

func (f *fakeAgent) listenTCP(token string) string {
	f.t.Helper()
	f.token = token
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		f.t.Fatal(err)
	}
	f.serve(l, "tcp")
	return "http://" + l.Addr().String()
}

func (f *fakeAgent) serve(l net.Listener, transport string) {
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { f.handle(transport, w, r) })}
	go func() { _ = srv.Serve(l) }()
	f.t.Cleanup(func() { _ = srv.Close() })
}

func (f *fakeAgent) handle(transport string, w http.ResponseWriter, r *http.Request) {
	body, _ := io.ReadAll(r.Body)
	auth := r.Header.Get("Authorization")
	f.mu.Lock()
	f.requests = append(f.requests, recorded{Transport: transport, Method: r.Method, Path: r.URL.Path, Host: r.Host,
		Authorization: auth, HasAuthorization: r.Header["Authorization"] != nil, ContentType: r.Header.Get("Content-Type"), Body: body})
	f.mu.Unlock()

	fail := func(status int, code, message string) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_ = json.NewEncoder(w).Encode(map[string]any{"error": map[string]string{"code": code, "message": message}})
	}
	if transport == "tcp" {
		if subtle.ConstantTimeCompare([]byte(auth), []byte("Bearer "+f.token)) != 1 {
			fail(401, "invalid_link_token", "missing or wrong link token")
			return
		}
		switch r.URL.Path {
		case "/v1/login", "/v1/logout", "/v1/org", "/v1/environment", "/v1/link":
			fail(403, "forbidden", "control requests are served on the Unix socket only")
			return
		}
	}
	switch r.Method + " " + r.URL.Path {
	case "GET /v1/status":
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"agent_version": "0.0.0-fake", "protocol": 1, "mode": "user",
			"signed_in": true, "server": "https://esr.example.com", "environment": f.environment})
	case "POST /v1/resolve":
		var req struct{ Project, Version *string }
		dec := json.NewDecoder(bytes.NewReader(body))
		if dec.Decode(&req) != nil || req.Project == nil || req.Version == nil {
			fail(400, "bad_request", "project and version are required")
			return
		}
		if f.raw != nil {
			conn, _, err := w.(http.Hijacker).Hijack()
			if err == nil {
				_, _ = conn.Write([]byte(*f.raw))
				_ = conn.Close()
			}
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(f.status)
		_ = json.NewEncoder(w).Encode(f.body)
	case "POST /v1/overrides":
		if f.overridesStatus == 0 { // a hanging agent
			<-f.closing
			return
		}
		if f.overridesStatus != 204 {
			fail(f.overridesStatus, "internal", "override report failed")
			return
		}
		w.WriteHeader(204)
	default:
		fail(404, "not_found", "not found")
	}
}

// testRuntime is a runtime over a map instead of the process environment.
func testRuntime(environ map[string]string, stderr io.Writer, cwd string) runtime {
	return runtime{lookup: func(k string) (string, bool) { v, ok := environ[k]; return v, ok }, stderr: stderr, cwd: cwd}
}

// shortTempDir is a temp dir with a short path: Unix socket paths are
// limited to about 100 bytes, which t.TempDir() can exceed.
func shortTempDir(t *testing.T) string {
	t.Helper()
	dir, err := os.MkdirTemp("", "esr")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	return dir
}
