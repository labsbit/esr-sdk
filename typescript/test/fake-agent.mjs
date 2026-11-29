// An in-process fake agent speaking the library side of the local channel
// (contracts §7.1, §7.2) over a real Unix socket and over TCP with a link
// token. Same behaviour as sdk/testing/fake_agent.py.

import { timingSafeEqual } from 'node:crypto';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';

const CONTROL = new Set(['/v1/login', '/v1/logout', '/v1/org', '/v1/environment', '/v1/link']);

export class FakeAgent {
  /** `response` answers POST /v1/resolve: {status, body}, or {raw: "bytes sent instead of HTTP"}. */
  constructor(response, { environment = 'development', overridesStatus = 204 } = {}) {
    this.response = response;
    this.environment = environment;
    this.overridesStatus = overridesStatus;
    this.requests = [];
    this.token = undefined;
    this.servers = [];
  }

  of(path) {
    return this.requests.filter((r) => r.path === path);
  }

  async listenUnix(path) {
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
    await this.#listen('unix', (server, done) => server.listen(path, done));
    return path;
  }

  /** Returns the URL. */
  async listenTcp(token = 'esrl_test') {
    this.token = token;
    const server = await this.#listen('tcp', (s, done) => s.listen(0, '127.0.0.1', done));
    return `http://127.0.0.1:${server.address().port}`;
  }

  #listen(transport, start) {
    const server = createServer((req, res) => this.#handle(transport, req, res));
    this.servers.push(server);
    return new Promise((resolve, reject) => {
      server.once('error', reject);
      start(server, () => resolve(server));
    });
  }

  async close() {
    await Promise.all(
      this.servers.map(
        (s) =>
          new Promise((resolve) => {
            s.close(resolve);
            s.closeAllConnections();
          }),
      ),
    );
    this.servers = [];
  }

  #handle(transport, req, res) {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      const raw = Buffer.concat(chunks).toString('utf8');
      let body;
      try {
        body = raw === '' ? undefined : JSON.parse(raw);
      } catch {
        body = undefined;
      }
      const authorization = req.headers['authorization'];
      this.requests.push({ transport, method: req.method, path: req.url, body, raw, host: req.headers['host'], authorization, contentType: req.headers['content-type'] });
      const send = (status, answer) => {
        if (status === 204) {
          res.writeHead(204, { Connection: 'close' }).end();
          return;
        }
        const payload = JSON.stringify(answer);
        res.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(payload), Connection: 'close' }).end(payload);
      };
      const fail = (status, code, message) => send(status, { error: { code, message } });

      if (transport === 'tcp') {
        const got = Buffer.from(authorization ?? '');
        const want = Buffer.from(`Bearer ${this.token}`);
        if (got.length !== want.length || !timingSafeEqual(got, want)) return fail(401, 'invalid_link_token', 'missing or wrong link token');
        if (CONTROL.has(req.url)) return fail(403, 'forbidden', 'control requests are served on the Unix socket only');
      }
      switch (`${req.method} ${req.url}`) {
        case 'GET /v1/status':
          return send(200, { agent_version: '0.0.0-fake', protocol: 1, mode: 'user', signed_in: true, server: 'https://esr.example.com', environment: this.environment });
        case 'POST /v1/resolve':
          if (typeof body?.project !== 'string' || typeof body?.version !== 'string') return fail(400, 'bad_request', 'project and version are required');
          if (this.response.raw !== undefined) {
            res.socket.end(this.response.raw);
            return undefined;
          }
          return send(this.response.status, this.response.body);
        case 'POST /v1/overrides':
          if (this.overridesStatus === 0) return undefined; // a hanging agent
          if (this.overridesStatus !== 204) return fail(this.overridesStatus, 'internal', 'override report failed');
          return send(204);
        default:
          return fail(404, 'not_found', 'not found');
      }
    });
  }
}

/** A temp dir with a short path (Unix socket paths are limited to about 100 bytes), removed after the test. */
export function tempDir(t) {
  const dir = mkdtempSync(join(tmpdir(), 'esr'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

/** A runtime over a plain object instead of the process. */
export function runtime(environ, cwd = '/') {
  const lines = [];
  return { environ, cwd, warn: (line) => lines.push(line), lines };
}
