package esr

// Client of the local channel (docs/contracts.md §7.1, §7.2): HTTP/1.1 with
// JSON bodies over the agent's Unix socket or, for containers, over TCP with
// a link token.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	connectTimeout  = 2 * time.Second  // to connect
	responseTimeout = 30 * time.Second // for the response
	reportTimeout   = 2 * time.Second  // override report and status lookup: best effort
	maxBody         = 64 << 20
	userAgent       = "esr-go/1"
)

// connectError: no connection to the agent. The reason is short and has no
// values in it.
type connectError struct{ reason string }

func (e *connectError) Error() string { return e.reason }

// protocolError: connected, but no usable HTTP answer (timeout, hang-up,
// garbage).
type protocolError struct{ reason string }

func (e *protocolError) Error() string { return e.reason }

// agent says where the agent listens: sock != "" (Unix socket) or base (TCP).
type agent struct {
	sock  string
	base  string // "http://host:port[/prefix]" without trailing slash
	shown string // ESR_AGENT_URL as given, for messages
	token string
}

// address is the socket path or the URL, for messages.
func (a *agent) address() string {
	if a.sock != "" {
		return a.sock
	}
	return a.shown
}

// findAgent implements §7.1: ESR_AGENT_SOCK, then ESR_AGENT_URL (with
// ESR_AGENT_TOKEN), then $HOME/.esr/agent.sock. Empty variables count as
// unset.
func findAgent(lookup func(string) (string, bool)) (*agent, error) {
	if sock, _ := lookup("ESR_AGENT_SOCK"); sock != "" {
		return &agent{sock: sock}, nil
	}
	if raw, _ := lookup("ESR_AGENT_URL"); raw != "" {
		u, err := url.Parse(raw)
		if err != nil || u.Scheme != "http" || u.Hostname() == "" || u.RawQuery != "" || u.Fragment != "" || u.User != nil {
			return &agent{shown: raw}, &connectError{"ESR_AGENT_URL must look like http://host:port"}
		}
		token, _ := lookup("ESR_AGENT_TOKEN")
		return &agent{base: "http://" + u.Host + strings.TrimRight(u.Path, "/"), shown: strings.TrimRight(raw, "/"), token: token}, nil
	}
	home, _ := lookup("HOME")
	if home == "" {
		home, _ = lookup("USERPROFILE")
	}
	if home == "" {
		home, _ = os.UserHomeDir()
	}
	return &agent{sock: filepath.Join(home, ".esr", "agent.sock")}, nil
}

func connectReason(err error) string {
	var ne net.Error
	switch {
	case errors.Is(err, context.DeadlineExceeded), errors.As(err, &ne) && ne.Timeout():
		return "no connection within 2 seconds"
	case errors.Is(err, fs.ErrNotExist):
		return "no socket there"
	case errors.Is(err, syscall.ECONNREFUSED):
		return "nothing is listening"
	case errors.Is(err, fs.ErrPermission):
		return "permission denied"
	}
	var dns *net.DNSError
	if errors.As(err, &dns) {
		return "host name not found"
	}
	var errno syscall.Errno
	if errors.As(err, &errno) {
		return errno.Error()
	}
	return "connection failed"
}

// request sends one request. decoded is the JSON body, nil if it is not JSON.
// The error is a *connectError or a *protocolError.
func (a *agent) request(method, path string, body any, timeout time.Duration) (status int, decoded []byte, err error) {
	dialer := &net.Dialer{Timeout: connectTimeout}
	transport := &http.Transport{
		Proxy:             nil, // never through a proxy
		DisableKeepAlives: true,
		DialContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
			var conn net.Conn
			var err error
			if a.sock != "" {
				conn, err = dialer.DialContext(ctx, "unix", a.sock)
			} else {
				conn, err = dialer.DialContext(ctx, "tcp", addr)
			}
			if err != nil {
				return nil, &connectError{connectReason(err)}
			}
			return conn, nil
		},
	}
	defer transport.CloseIdleConnections()
	client := &http.Client{
		Transport:     transport,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	total := timeout // best-effort requests get 2 seconds in all
	if timeout > connectTimeout {
		total += connectTimeout
	}
	ctx, cancel := context.WithTimeout(context.Background(), total)
	defer cancel()

	target := "http://esr-agent" + path // host name used over the socket (§7.1)
	if a.sock == "" {
		target = a.base + path
	}
	var payload io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return 0, nil, &protocolError{"the request could not be encoded"}
		}
		payload = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, target, payload)
	if err != nil {
		return 0, nil, &connectError{"ESR_AGENT_URL must look like http://host:port"}
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", userAgent)
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if a.sock == "" && a.token != "" {
		req.Header.Set("Authorization", "Bearer "+a.token)
	}
	resp, err := client.Do(req)
	if err != nil {
		var ce *connectError
		if errors.As(err, &ce) {
			return 0, nil, ce
		}
		if errors.Is(err, context.DeadlineExceeded) {
			return 0, nil, &protocolError{"no answer within " + seconds(timeout)}
		}
		return 0, nil, &protocolError{"the connection broke before a complete answer arrived"}
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxBody+1))
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			return 0, nil, &protocolError{"no answer within " + seconds(timeout)}
		}
		return 0, nil, &protocolError{"the connection broke before a complete answer arrived"}
	}
	if len(raw) > maxBody {
		return 0, nil, &protocolError{"the answer is too large"}
	}
	if !json.Valid(raw) {
		raw = nil
	}
	return resp.StatusCode, raw, nil
}

func seconds(d time.Duration) string {
	return strconv.FormatFloat(d.Seconds(), 'g', -1, 64) + " seconds"
}
