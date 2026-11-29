// Client of the local channel (docs/contracts.md §7.1, §7.2): HTTP/1.1 with
// JSON bodies over the agent's Unix socket or, for containers, over TCP with
// a link token. node:http only.

import { request as httpRequest, type RequestOptions } from 'node:http';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { clearTimeout, setTimeout } from 'node:timers';
import { URL } from 'node:url';
import { TextDecoder } from 'node:util';

export const CONNECT_TIMEOUT = 2_000; // ms to connect
export const RESPONSE_TIMEOUT = 30_000; // ms for the response
export const REPORT_TIMEOUT = 2_000; // override report and status lookup: best effort
const MAX_BODY = 64 * 1024 * 1024;
const USER_AGENT = 'esr-typescript/1';

/** No connection to the agent. The reason is short and has no values in it. */
export class ConnectError extends Error {
  /** Set when the agent's address itself is unusable. */
  agent?: Agent;
}

/** Connected, but no usable HTTP answer (timeout, hang-up, garbage). */
export class ProtocolError extends Error {}

/** Where the agent listens: `sock` (Unix socket) or host and port (TCP). */
export interface Agent {
  readonly sock?: string;
  readonly host?: string;
  readonly port?: number;
  /** Path prefix of ESR_AGENT_URL, without trailing slash. */
  readonly prefix: string;
  readonly token?: string;
  /** The socket path or the URL, for messages. */
  readonly address: string;
}

export type Environ = Readonly<Record<string, string | undefined>>;

const BAD_URL = 'ESR_AGENT_URL must look like http://host:port';

/**
 * §7.1: ESR_AGENT_SOCK, then ESR_AGENT_URL (with ESR_AGENT_TOKEN), then
 * $HOME/.esr/agent.sock. Empty variables count as unset. Throws ConnectError
 * (with `agent` set) for an unusable ESR_AGENT_URL.
 */
export function findAgent(environ: Environ): Agent {
  const sock = environ['ESR_AGENT_SOCK'];
  if (sock) return { sock, prefix: '', address: sock };
  const raw = environ['ESR_AGENT_URL'];
  if (raw) {
    const bad = (): ConnectError => {
      const e = new ConnectError(BAD_URL);
      e.agent = { host: '', prefix: '', address: raw };
      return e;
    };
    let url: URL;
    try {
      url = new URL(raw);
    } catch {
      throw bad();
    }
    if (url.protocol !== 'http:' || url.hostname === '' || url.search !== '' || url.hash !== '' || url.username !== '' || url.password !== '') {
      throw bad();
    }
    const host = url.hostname.replace(/^\[(.*)\]$/, '$1'); // IPv6 literal
    const port = url.port === '' ? 80 : Number(url.port);
    const prefix = url.pathname.replace(/\/+$/, '');
    const token = environ['ESR_AGENT_TOKEN'];
    return {
      host,
      port,
      prefix,
      address: raw.replace(/\/+$/, ''),
      ...(token ? { token } : {}),
    };
  }
  const home = environ['HOME'] || environ['USERPROFILE'] || homedir();
  const path = join(home, '.esr', 'agent.sock');
  return { sock: path, prefix: '', address: path };
}

function connectReason(code: string | undefined): string {
  switch (code) {
    case 'ENOENT':
      return 'no socket there';
    case 'ECONNREFUSED':
      return 'nothing is listening';
    case 'EACCES':
    case 'EPERM':
      return 'permission denied';
    case 'ENOTFOUND':
    case 'EAI_AGAIN':
      return 'host name not found';
    default:
      return 'connection failed';
  }
}

export interface AgentResponse {
  status: number;
  /** The decoded JSON body; undefined if the body is not JSON. */
  body: unknown;
}

/** Sends one request. Rejects with ConnectError or ProtocolError. */
export function request(agent: Agent, method: string, path: string, body?: unknown, responseTimeout: number = RESPONSE_TIMEOUT): Promise<AgentResponse> {
  return new Promise<AgentResponse>((resolve, reject) => {
    const headers: Record<string, string> = { Accept: 'application/json', 'User-Agent': USER_AGENT, Connection: 'close' };
    let payload: string | undefined;
    if (body !== undefined) {
      payload = JSON.stringify(body);
      headers['Content-Type'] = 'application/json';
    }
    const options: RequestOptions = { path: agent.prefix + path, method, headers, agent: false };
    if (agent.sock !== undefined) {
      options.socketPath = agent.sock;
      headers['Host'] = 'esr-agent'; // host name used over the socket (§7.1)
    } else {
      options.host = agent.host as string;
      options.port = agent.port as number;
      if (agent.token) headers['Authorization'] = `Bearer ${agent.token}`;
    }

    let settled = false;
    let connected = false;
    const broke = (): Error => new ProtocolError('the connection broke before a complete answer arrived');
    const settle = (act: () => void): void => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      act();
    };
    let timer = setTimeout(() => {
      settle(() => reject(new ConnectError(`no connection within ${CONNECT_TIMEOUT / 1000} seconds`)));
      req.destroy();
    }, CONNECT_TIMEOUT);

    const req = httpRequest(options, (res) => {
      const chunks: Uint8Array[] = [];
      let size = 0;
      res.on('data', (chunk) => {
        size += chunk.length;
        if (size > MAX_BODY) {
          settle(() => reject(new ProtocolError('the answer is too large')));
          req.destroy();
          return;
        }
        chunks.push(chunk);
      });
      res.on('error', () => settle(() => reject(broke())));
      res.on('close', () => {
        if (!res.complete) settle(() => reject(broke()));
      });
      res.on('end', () => {
        if (!res.complete) {
          settle(() => reject(broke()));
          return;
        }
        const raw = new Uint8Array(size);
        let offset = 0;
        for (const chunk of chunks) {
          raw.set(chunk, offset);
          offset += chunk.length;
        }
        let decoded: unknown;
        try {
          decoded = size === 0 ? undefined : JSON.parse(new TextDecoder('utf-8').decode(raw));
        } catch {
          decoded = undefined;
        }
        settle(() => resolve({ status: res.statusCode ?? 0, body: decoded }));
      });
    });
    req.on('socket', (socket) => {
      const onConnect = (): void => {
        if (settled) return;
        connected = true;
        clearTimeout(timer);
        timer = setTimeout(() => {
          settle(() => reject(new ProtocolError(`no answer within ${responseTimeout / 1000} seconds`)));
          req.destroy();
        }, responseTimeout);
      };
      if (socket.connecting) socket.once('connect', onConnect);
      else onConnect();
    });
    req.on('error', (err) => {
      settle(() => reject(connected ? broke() : new ConnectError(connectReason(err.code))));
    });
    req.end(payload);
  });
}
