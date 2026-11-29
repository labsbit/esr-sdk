// Loading (docs/contracts.md §8.2) and errors (§8.5), independent of how the
// settings were declared.

import { readFileSync } from 'node:fs';
import { resolve as resolvePath } from 'node:path';
import process from 'node:process';
import { TextDecoder } from 'node:util';

import { type Agent, ConnectError, type Environ, findAgent, ProtocolError, REPORT_TIMEOUT, request } from './agent.js';
import { coerce, type FieldType, INVALID, parseDotenv } from './core.js';

export type SettingsErrorCode =
  | 'agent_unavailable'
  | 'not_signed_in'
  | 'forbidden'
  | 'not_found'
  | 'version_mismatch'
  | 'server_unreachable'
  | 'agent_error'
  | 'invalid_settings';

/**
 * Settings could not be loaded. The message says what to do and never
 * contains a value. For `invalid_settings`, `missing` and `invalid` hold the
 * variable names, sorted.
 */
export class SettingsError extends Error {
  readonly code: SettingsErrorCode;
  readonly missing: readonly string[];
  readonly invalid: readonly string[];

  constructor(code: SettingsErrorCode, message: string, missing: readonly string[] = [], invalid: readonly string[] = []) {
    super(message);
    this.name = 'SettingsError';
    this.code = code;
    this.missing = missing;
    this.invalid = invalid;
  }
}

/** One declared field, as the loader sees it. */
export interface FieldSpec {
  readonly name: string;
  readonly type: FieldType;
  readonly variable: string;
  readonly hasDefault: boolean;
  readonly default?: unknown;
}

export interface DeclarationSpec {
  readonly project: string;
  readonly version: string;
  /** Path of the .env file instead of `.env` in the working directory. */
  readonly envFile?: string | undefined;
  readonly fields: readonly FieldSpec[];
}

/** The process as the loader sees it; tests substitute it. */
export interface Runtime {
  readonly environ: Environ;
  readonly warn: (line: string) => void;
  readonly cwd: string;
}

export function processRuntime(): Runtime {
  return {
    environ: process.env,
    warn: (line) => {
      try {
        process.stderr.write(line + '\n');
      } catch {
        // stderr is gone; nothing to do
      }
    },
    cwd: process.cwd(),
  };
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

/** Agent-supplied text for a message: one line, printable, bounded. */
function clip(text: unknown, limit = 200): string {
  if (typeof text !== 'string') return '';
  const chars = Array.from(text.replace(/[\p{C}\p{Z}]/gu, ' ').trim());
  return chars.length > limit ? chars.slice(0, limit).join('') + '…' : chars.join('');
}

function unavailable(agent: Agent | undefined, reason: string): SettingsError {
  if (agent !== undefined && agent.sock === undefined) {
    return new SettingsError(
      'agent_unavailable',
      `esr: cannot reach the esr agent at ${agent.address} (ESR_AGENT_URL): ${reason}. ` +
        'On the host, run `esr login` and then `esr link`, and put the ESR_AGENT_URL and ESR_AGENT_TOKEN it ' +
        "prints into the container's environment. For tests and CI without an agent, set ESR_OFFLINE=1.",
    );
  }
  const where = agent !== undefined ? ` at ${agent.address}` : '';
  return new SettingsError(
    'agent_unavailable',
    `esr: cannot reach the esr agent${where}: ${reason}. ` +
      'Run `esr login` to start it and sign in, then start the app again. In a deployment, start the app with ' +
      '`esr run -- <command>`. For tests and CI without an agent, set ESR_OFFLINE=1.',
  );
}

/** The agent's current environment, for the `forbidden` message. */
async function environmentOf(agent: Agent): Promise<string> {
  try {
    const { status, body } = await request(agent, 'GET', '/v1/status', undefined, REPORT_TIMEOUT);
    return status === 200 && isRecord(body) ? clip(body['environment'], 100) : '';
  } catch {
    return '';
  }
}

async function agentFailure(decl: DeclarationSpec, agent: Agent, status: number, body: unknown): Promise<SettingsError> {
  const err = isRecord(body) && isRecord(body['error']) ? body['error'] : undefined;
  const code = err !== undefined && typeof err['code'] === 'string' ? err['code'] : undefined;
  const message = err !== undefined ? clip(err['message']) : '';
  const p = decl.project;
  const v = decl.version;
  if (status !== 200) {
    switch (code) {
      case 'not_signed_in':
        return new SettingsError('not_signed_in', 'esr: the esr agent is not signed in. Run `esr login`, then start the app again.');
      case 'session_expired':
        return new SettingsError('not_signed_in', 'esr: your esr session has expired. Run `esr login`, then start the app again.');
      case 'forbidden': {
        const env = await environmentOf(agent);
        const where = env !== '' ? `environment "${env}"` : "the agent's current environment (see `esr status`)";
        return new SettingsError(
          'forbidden',
          `esr: no access to project "${p}", version "${v}" in ${where}. Ask an admin of your organisation for ` +
            'access to this project and environment, or switch to an environment you may use with ' +
            '`esr env use <name>`.',
        );
      }
      case 'not_found':
        return new SettingsError(
          'not_found',
          `esr: project "${p}" or its version "${v}" does not exist (or you may not see it). Check project and ` +
            'version in the settings declaration in the code, and the organisation in `esr status`.',
        );
      case 'version_mismatch':
        return new SettingsError(
          'version_mismatch',
          `esr: the deployment token is not for project "${p}", version "${v}" (or not for this environment). ` +
            'Use the token of this deployment (ESR_TOKEN), or fix project and version in the settings declaration.',
        );
      case 'server_unreachable':
        return new SettingsError(
          'server_unreachable',
          'esr: the esr agent cannot reach the env-plane server and has no values it may serve. Check the ' +
            'network connection and start the app again.',
        );
    }
  }
  let detail = message;
  let hint = 'Update esr with `esr update` and try again.';
  if (status === 200) {
    detail = 'the answer is not a valid resolve response';
  } else if (code === 'invalid_link_token') {
    hint = "Check ESR_AGENT_TOKEN: the link token dies with the agent's session; run `esr link` on the host to get the current one.";
  } else if (code === 'bad_request') {
    hint = 'The agent did not understand the request (internal error): update esr with `esr update`.';
  }
  const shown = code ? `"${clip(code, 60)}"` : 'none';
  return new SettingsError(
    'agent_error',
    `esr: unexpected answer from the esr agent at ${agent.address} (status ${status}, code ${shown})` + (detail !== '' ? `: ${detail}` : '') + `. ${hint}`,
  );
}

function invalidSettings(decl: DeclarationSpec, missing: string[], invalid: Map<string, string>, userValues: ReadonlySet<string>): SettingsError {
  const plain = missing.filter((n) => !userValues.has(n));
  const own = missing.filter((n) => userValues.has(n));
  const names = [...invalid.keys()].sort(byCodeUnit);
  const lines = [`esr: the settings of project "${decl.project}", version "${decl.version}" cannot be loaded.`];
  if (plain.length > 0) lines.push('  missing: ' + plain.join(', '));
  if (own.length > 0) lines.push('  missing, your own value is needed: ' + own.join(', '));
  if (names.length > 0) lines.push('  invalid: ' + names.map((n) => `${n} (expected ${invalid.get(n)})`).join(', '));
  if (plain.length > 0) {
    lines.push('Missing values: set them in env-plane for this project, version and environment, or locally in .env or the process environment.');
  }
  if (own.length > 0) lines.push('User-specific secrets: every user must set their own value in env-plane (or locally in .env).');
  if (names.length > 0) lines.push('Invalid values: correct them where they are set (the process environment, .env or env-plane).');
  return new SettingsError('invalid_settings', lines.join('\n'), missing, names);
}

/** Sorts like the other libraries: by code point (equal to code unit order for the names that occur). */
function byCodeUnit(a: string, b: string): number {
  const x = Array.from(a);
  const y = Array.from(b);
  for (let i = 0; i < x.length && i < y.length; i++) {
    const d = (x[i] as string).codePointAt(0)! - (y[i] as string).codePointAt(0)!;
    if (d !== 0) return d;
  }
  return x.length - y.length;
}

interface AgentValue {
  value: string;
  kind: string;
}

/** The values of a LocalResolveResponse, or undefined if it is malformed. */
function parseResolve(body: unknown): { values: Map<string, AgentValue>; userValues: Set<string> } | undefined {
  if (!isRecord(body) || !Array.isArray(body['values'])) return undefined;
  const values = new Map<string, AgentValue>();
  for (const v of body['values'] as unknown[]) {
    if (!isRecord(v)) return undefined;
    const { name, value, kind } = v;
    if (typeof name !== 'string' || typeof value !== 'string' || typeof kind !== 'string') return undefined;
    values.set(name, { value, kind });
  }
  const user = body['missing_user_values'] ?? [];
  if (!Array.isArray(user) || !user.every((x) => typeof x === 'string')) return undefined;
  return { values, userValues: new Set(user as string[]) };
}

function readDotenv(decl: DeclarationSpec, rt: Runtime): Map<string, string> {
  let path = rt.environ['ESR_ENV_FILE'];
  if (path === undefined) path = decl.envFile ?? '.env';
  if (path === '') return new Map();
  path = resolvePath(rt.cwd, path);
  let data: Uint8Array;
  try {
    data = readFileSync(path);
  } catch (e) {
    const code = (e as { code?: string }).code;
    if (code !== 'ENOENT' && code !== 'ENOTDIR') rt.warn(`esr: warning: .env file ${path} could not be read and was ignored`);
    return new Map();
  }
  const { values, invalidLines } = parseDotenv(new TextDecoder('utf-8', { ignoreBOM: true }).decode(data));
  for (const n of invalidLines) rt.warn(`esr: warning: .env line ${n} is not valid and was ignored`);
  return values;
}

/** Loads the declared fields; resolves to the values by field name or rejects with a SettingsError. */
export async function load(decl: DeclarationSpec, rt: Runtime = processRuntime()): Promise<Record<string, unknown>> {
  const has = (name: string): boolean => Object.hasOwn(rt.environ, name) && rt.environ[name] !== undefined;

  // 1. The agent, unless ESR_OFFLINE is exactly "1". Any failure stops here.
  let agent: Agent | undefined;
  let agentValues = new Map<string, AgentValue>();
  let userValues = new Set<string>();
  if (rt.environ['ESR_OFFLINE'] !== '1') {
    let answer;
    try {
      agent = findAgent(rt.environ);
      answer = await request(agent, 'POST', '/v1/resolve', { project: decl.project, version: decl.version });
    } catch (e) {
      if (e instanceof ConnectError) throw unavailable(e.agent ?? agent, e.message);
      if (e instanceof ProtocolError) {
        throw new SettingsError(
          'agent_error',
          `esr: no usable answer from the esr agent at ${agent?.address ?? '?'} (status none, code none): ${e.message}. ` +
            'Check `esr status`; update esr with `esr update` if this persists.',
        );
      }
      throw e;
    }
    const parsed = answer.status === 200 ? parseResolve(answer.body) : undefined;
    if (parsed === undefined) throw await agentFailure(decl, agent, answer.status, answer.body);
    agentValues = parsed.values;
    userValues = parsed.userValues;
  }

  // 2. The .env file.
  const dotenv = readDotenv(decl, rt);

  // 3.–5. First source that has the variable; coerce; collect every problem.
  const values: Record<string, unknown> = Object.create(null) as Record<string, unknown>;
  const missing = new Set<string>();
  const invalid = new Map<string, string>();
  const overrides = new Map<string, string>(); // variable -> "the environment" | ".env"
  for (const f of decl.fields) {
    const name = f.variable;
    let raw: string;
    let source = '';
    const fromAgent = agentValues.get(name);
    if (has(name)) {
      raw = rt.environ[name] as string;
      source = 'the environment';
    } else if (dotenv.has(name)) {
      raw = dotenv.get(name) as string;
      source = '.env';
    } else if (fromAgent !== undefined) {
      raw = fromAgent.value;
    } else if (f.hasDefault) {
      values[f.name] = f.default;
      continue;
    } else {
      missing.add(name);
      continue;
    }
    if (source !== '' && fromAgent !== undefined && (fromAgent.kind === 'secret' || fromAgent.kind === 'provider_token') && fromAgent.value !== raw) {
      overrides.set(name, source);
    }
    const value = coerce(f.type, raw);
    if (value === INVALID) invalid.set(name, f.type);
    else values[f.name] = value;
  }
  if (missing.size > 0 || invalid.size > 0) {
    throw invalidSettings(decl, [...missing].sort(byCodeUnit), invalid, userValues);
  }

  // 6. Secret overrides: warn and report names. Never a value.
  if (overrides.size > 0) {
    const names = [...overrides.keys()].sort(byCodeUnit);
    for (const name of names) rt.warn(`esr: warning: secret ${name} is overridden by ${overrides.get(name)}`);
    if (agent !== undefined) {
      try {
        await request(agent, 'POST', '/v1/overrides', { project: decl.project, version: decl.version, fields: names }, REPORT_TIMEOUT);
      } catch {
        // best effort
      }
    }
  }
  return values;
}
