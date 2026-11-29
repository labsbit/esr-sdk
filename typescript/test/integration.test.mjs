// The library against a fake agent over a real Unix socket and over TCP with
// a link token (contracts §7.1, §7.2), plus the parts of §8 the shared
// fixtures cannot express: agent discovery, the .env location, warnings,
// messages, and the declaration idiom.

import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { join } from 'node:path';
import { test } from 'node:test';

import { bool, float, int, json, list, loadSettings, SettingsError, str } from '../dist/index.js';
import { specsOf } from '../dist/fields.js';
import { load } from '../dist/settings.js';
import { FakeAgent, runtime, tempDir } from './fake-agent.mjs';

const SECRET = 'postgres://server-secret/db';

const answer = (values, missingUserValues = []) => ({
  status: 200,
  body: {
    project: 'shop',
    version: 'main',
    environment: 'development',
    values: values.map(([name, value, kind]) => ({ name, value, kind, env_inject: false })),
    missing_user_values: missingUserValues,
  },
});
const BASE = answer([
  ['DATABASE_URL', SECRET, 'secret'],
  ['DEBUG', 'true', 'config'],
  ['WORKERS', '8', 'config'],
]);
const FIELDS = { databaseUrl: str(), debug: bool({ default: false }), workers: int({ default: 2 }) };
const decl = (fields = FIELDS, extra = {}) => ({ project: 'shop', version: 'main', fields: specsOf(fields), ...extra });

async function agentOn(t, response = BASE, options) {
  const agent = new FakeAgent(response, options);
  t.after(() => agent.close());
  return agent;
}

/** Loads with a plain object as environment; the .env file is off unless the object says otherwise. */
async function run(environ, fields = FIELDS) {
  const rt = runtime({ ESR_ENV_FILE: '', ...environ });
  return { values: { ...(await load(decl(fields), rt)) }, lines: rt.lines };
}

async function fails(environ, code, ...contains) {
  let error;
  try {
    await run(environ);
  } catch (e) {
    error = e;
  }
  assert.ok(error instanceof SettingsError, `expected SettingsError ${code}, got ${error}`);
  assert.equal(error.code, code);
  assert.equal(error.name, 'SettingsError');
  for (const part of ['esr: ', ...contains]) assert.ok(error.message.includes(part), `message must contain ${part}: ${error.message}`);
  assert.ok(!error.message.includes(SECRET));
  return error.message;
}

test('unix socket', async (t) => {
  const sock = join(tempDir(t), 'agent.sock');
  const agent = await agentOn(t);
  await agent.listenUnix(sock);
  const { values, lines } = await run({ ESR_AGENT_SOCK: sock });
  assert.deepEqual(values, { databaseUrl: SECRET, debug: true, workers: 8 });
  assert.deepEqual(lines, []);
  assert.equal(agent.requests.length, 1);
  const [r] = agent.requests;
  assert.deepEqual([r.transport, r.method, r.path, r.host, r.contentType, r.authorization], ['unix', 'POST', '/v1/resolve', 'esr-agent', 'application/json', undefined]);
  assert.equal(r.raw, '{"project":"shop","version":"main"}');
});

test('default socket in the home directory', async (t) => {
  const home = tempDir(t);
  const agent = await agentOn(t);
  await agent.listenUnix(join(home, '.esr', 'agent.sock'));
  assert.equal((await run({ HOME: home })).values.workers, 8);
});

test('TCP with link token', async (t) => {
  const agent = await agentOn(t);
  const url = await agent.listenTcp('esrl_good');
  const { values, lines } = await run({ ESR_AGENT_URL: url + '/', ESR_AGENT_TOKEN: 'esrl_good', DATABASE_URL: 'local' });
  assert.equal(values.databaseUrl, 'local');
  assert.deepEqual(lines, ['esr: warning: secret DATABASE_URL is overridden by the environment']);
  const [resolve, report] = agent.requests;
  assert.deepEqual([resolve.transport, resolve.path, resolve.authorization, `http://${resolve.host}`], ['tcp', '/v1/resolve', 'Bearer esrl_good', url]);
  assert.deepEqual([report.path, report.authorization], ['/v1/overrides', 'Bearer esrl_good']);
  assert.deepEqual(report.body, { project: 'shop', version: 'main', fields: ['DATABASE_URL'] });
});

test('TCP with a wrong or missing token', async (t) => {
  const agent = await agentOn(t);
  const url = await agent.listenTcp('esrl_good');
  for (const environ of [{ ESR_AGENT_TOKEN: 'esrl_bad' }, {}, { ESR_AGENT_TOKEN: '' }]) {
    const message = await fails({ ...environ, ESR_AGENT_URL: url }, 'agent_error', 'status 401', 'code "invalid_link_token"', 'ESR_AGENT_TOKEN', '`esr link`');
    assert.ok(!message.includes('esrl_bad'));
  }
});

test('agent discovery order', async (t) => {
  const home = tempDir(t);
  const sock = join(home, 'x.sock');
  const [a, b, c] = [await agentOn(t), await agentOn(t), await agentOn(t)];
  await a.listenUnix(sock);
  const url = await b.listenTcp();
  await c.listenUnix(join(home, '.esr', 'agent.sock'));
  const counts = () => [a, b, c].map((x) => x.of('/v1/resolve').length);
  await run({ HOME: home, ESR_AGENT_SOCK: sock, ESR_AGENT_URL: url, ESR_AGENT_TOKEN: 'esrl_test' });
  await run({ HOME: home, ESR_AGENT_SOCK: '', ESR_AGENT_URL: url, ESR_AGENT_TOKEN: 'esrl_test' });
  assert.deepEqual(counts(), [1, 1, 0]);
  await run({ HOME: home, ESR_AGENT_SOCK: '', ESR_AGENT_URL: '' });
  assert.deepEqual(counts(), [1, 1, 1]);
});

test('no agent', async (t) => {
  const sock = join(tempDir(t), 'agent.sock');
  await fails({ ESR_AGENT_SOCK: sock }, 'agent_unavailable', '`esr login`', 'esr run -- ', sock, 'ESR_OFFLINE=1');
  // a socket file nobody listens on
  writeFileSync(sock, '');
  await fails({ ESR_AGENT_SOCK: sock }, 'agent_unavailable', '`esr login`');
  // TCP: a port nobody listens on
  const port = await new Promise((resolve) => {
    const s = createServer().listen(0, '127.0.0.1', () => {
      const p = s.address().port;
      s.close(() => resolve(p));
    });
  });
  const message = await fails({ ESR_AGENT_URL: `http://127.0.0.1:${port}`, ESR_AGENT_TOKEN: 'esrl_secret_token' }, 'agent_unavailable', '`esr login`', '`esr link`');
  assert.ok(!message.includes('esrl_secret_token'));
  for (const bad of ['https://host:7377', 'host:7377', 'http://', 'http://host:port', 'ftp://host']) {
    await fails({ ESR_AGENT_URL: bad }, 'agent_unavailable', 'ESR_AGENT_URL');
  }
});

test('broken answers', async (t) => {
  const cases = [
    ['', ['status none']],
    ['hello\r\n\r\n', ['status none']],
    ['HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\n{', ['status none']],
    ['HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nnope', ['status 200']],
    ['HTTP/1.1 502 Bad Gateway\r\nContent-Length: 11\r\nConnection: close\r\n\r\n<html></h1>', ['status 502', 'code none']],
  ];
  for (const [raw, want] of cases) {
    const sock = join(tempDir(t), 'agent.sock');
    const agent = await agentOn(t, { raw });
    await agent.listenUnix(sock);
    await fails({ ESR_AGENT_SOCK: sock }, 'agent_error', ...want);
  }
});

test('forbidden names the environment', async (t) => {
  const sock = join(tempDir(t), 'agent.sock');
  const agent = await agentOn(t, { status: 403, body: { error: { code: 'forbidden', message: 'forbidden' } } }, { environment: 'staging' });
  await agent.listenUnix(sock);
  await fails({ ESR_AGENT_SOCK: sock }, 'forbidden', 'project "shop"', 'version "main"', 'environment "staging"', 'admin');
});

test('agent messages are bounded and single-line', async (t) => {
  const sock = join(tempDir(t), 'agent.sock');
  const agent = await agentOn(t, { status: 500, body: { error: { code: 'internal', message: 'boom\n' + 'x'.repeat(5000) } } });
  await agent.listenUnix(sock);
  const message = await fails({ ESR_AGENT_SOCK: sock }, 'agent_error', 'status 500, code "internal"');
  assert.ok(message.length < 600 && !message.includes('\n'));
});

test('override warning and report have names only', async (t) => {
  const dir = tempDir(t);
  const sock = join(dir, 'agent.sock');
  const agent = await agentOn(
    t,
    answer([
      ['DATABASE_URL', SECRET, 'secret'],
      ['API_KEY', 'esrp_token.value', 'provider_token'],
      ['DEBUG', 'true', 'config'],
    ]),
  );
  await agent.listenUnix(sock);
  const envFile = join(dir, 'my.env');
  writeFileSync(envFile, 'DATABASE_URL=postgres://local-override/db\nDEBUG=false\n');
  const { values, lines } = await run({ ESR_AGENT_SOCK: sock, ESR_ENV_FILE: envFile, API_KEY: 'sk-real-key' }, { databaseUrl: str(), apiKey: str(), debug: bool() });
  assert.deepEqual(values, { databaseUrl: 'postgres://local-override/db', apiKey: 'sk-real-key', debug: false });
  assert.deepEqual(lines, ['esr: warning: secret API_KEY is overridden by the environment', 'esr: warning: secret DATABASE_URL is overridden by .env']);
  const reports = agent.of('/v1/overrides');
  assert.equal(reports.length, 1);
  assert.equal(reports[0].raw, '{"project":"shop","version":"main","fields":["API_KEY","DATABASE_URL"]}');
  const everything = lines.join('\n') + agent.requests.map((r) => r.raw).join('\n');
  for (const value of [SECRET, 'local-override', 'sk-real-key', 'esrp_token.value']) assert.ok(!everything.includes(value));
});

test('a failing report is ignored', async (t) => {
  const sock = join(tempDir(t), 'agent.sock');
  const agent = await agentOn(t, BASE, { overridesStatus: 500 });
  await agent.listenUnix(sock);
  assert.equal((await run({ ESR_AGENT_SOCK: sock, DATABASE_URL: 'x' })).values.databaseUrl, 'x');
  assert.equal(agent.of('/v1/overrides').length, 1);
});

test('a hanging report is given up after two seconds', async (t) => {
  const sock = join(tempDir(t), 'agent.sock');
  const agent = await agentOn(t, BASE, { overridesStatus: 0 });
  await agent.listenUnix(sock);
  const start = Date.now();
  assert.equal((await run({ ESR_AGENT_SOCK: sock, DATABASE_URL: 'x' })).values.databaseUrl, 'x');
  const took = Date.now() - start;
  assert.ok(took > 1500 && took < 8000, `took ${took} ms`);
  assert.equal(agent.of('/v1/overrides').length, 1);
});

test('.env file', async (t) => {
  const dir = tempDir(t);
  const sock = join(dir, 'agent.sock');
  await (await agentOn(t)).listenUnix(sock);
  const sub = join(dir, 'sub');
  mkdirSync(sub);
  const workers = async (environ, cwd, extra = {}) => {
    const rt = runtime({ ESR_AGENT_SOCK: sock, ...environ }, cwd);
    const values = await load(decl(FIELDS, extra), rt);
    return [values.workers, rt.lines, values];
  };
  writeFileSync(join(dir, '.env'), 'WORKERS=3\n');
  writeFileSync(join(dir, 'other.env'), 'WORKERS=4\n');
  writeFileSync(join(dir, 'third.env'), 'WORKERS=5\n');
  assert.equal((await workers({}, dir))[0], 3, '.env in the working directory');
  assert.equal((await workers({}, sub))[0], 8, 'parent directories are not searched');
  assert.equal((await workers({}, dir, { envFile: 'other.env' }))[0], 4, 'declared path');
  assert.equal((await workers({ ESR_ENV_FILE: join(dir, 'third.env') }, dir, { envFile: 'other.env' }))[0], 5, 'ESR_ENV_FILE wins');
  assert.equal((await workers({ ESR_ENV_FILE: '' }, dir, { envFile: 'other.env' }))[0], 8, 'empty ESR_ENV_FILE disables the file');
  assert.equal((await workers({}, dir, { envFile: '' }))[0], 8, 'empty declared path disables the file');
  assert.deepEqual((await workers({ ESR_ENV_FILE: 'missing.env' }, dir)).slice(0, 2), [8, []], 'a missing file is fine');

  writeFileSync(join(dir, '.env'), 'WORKERS=3\nthis is bad secret-text\n\nX="unterminated secret-text\n');
  assert.deepEqual((await workers({}, dir)).slice(0, 2), [3, ['esr: warning: .env line 2 is not valid and was ignored', 'esr: warning: .env line 4 is not valid and was ignored']]);

  writeFileSync(join(dir, '.env'), Buffer.from([0xef, 0xbb, 0xbf, ...Buffer.from('WORKERS=6\r\nDATABASE_URL=a'), 0xff, ...Buffer.from('b\r\n')]));
  const [n, , values] = await workers({}, dir);
  assert.deepEqual([n, values.databaseUrl], [6, 'a\ufffdb'], 'BOM, CRLF, invalid UTF-8');

  const [m, lines] = await workers({}, sub, { envFile: '.' }); // a directory
  assert.equal(m, 8);
  assert.match(lines.join('\n'), /^esr: warning: \.env file .* could not be read and was ignored$/);
});

test('invalid settings lists everything', async (t) => {
  const sock = join(tempDir(t), 'agent.sock');
  await (await agentOn(t, answer([['WORKERS', 'many-secret-workers', 'secret'], ['BIG', '9007199254740992', 'config']], ['STRIPE_KEY']))).listenUnix(sock);
  let error;
  try {
    await run({ ESR_AGENT_SOCK: sock, DEBUG: 'maybe-secret' }, { workers: int(), stripeKey: str(), zeta: str(), alpha: str(), debug: bool(), big: int() });
  } catch (e) {
    error = e;
  }
  assert.ok(error instanceof SettingsError);
  assert.deepEqual([error.code, error.missing, error.invalid], ['invalid_settings', ['ALPHA', 'STRIPE_KEY', 'ZETA'], ['BIG', 'DEBUG', 'WORKERS']]);
  for (const part of ['missing: ALPHA, ZETA', 'your own value is needed: STRIPE_KEY', 'invalid: BIG (expected int), DEBUG (expected bool), WORKERS (expected int)', 'project "shop", version "main"']) {
    assert.ok(error.message.includes(part), error.message);
  }
  assert.ok(!error.message.includes('many-secret-workers') && !error.message.includes('maybe-secret'));
});

test('offline never connects', async (t) => {
  const sock = join(tempDir(t), 'agent.sock');
  const agent = await agentOn(t);
  await agent.listenUnix(sock);
  const { values } = await run({ ESR_AGENT_SOCK: sock, ESR_OFFLINE: '1', DATABASE_URL: 'sqlite://' });
  assert.deepEqual(values, { databaseUrl: 'sqlite://', debug: false, workers: 2 });
  assert.deepEqual(agent.requests, []);
});

test('integers stop at ±(2^53−1)', async () => {
  const fields = { a: int(), b: int(), c: list(int()) };
  const ok = await run({ ESR_OFFLINE: '1', A: '9007199254740991', B: '-9007199254740991', C: '[9007199254740991]' }, fields);
  assert.deepEqual(ok.values, { a: Number.MAX_SAFE_INTEGER, b: Number.MIN_SAFE_INTEGER, c: [Number.MAX_SAFE_INTEGER] });
  await assert.rejects(run({ ESR_OFFLINE: '1', A: '9007199254740992', B: '-9223372036854775808', C: '[9007199254740993]' }, fields), (e) => {
    assert.deepEqual(e.invalid, ['A', 'B', 'C']);
    return true;
  });
});

test('loadSettings: the declaration idiom, from the process', async (t) => {
  const sock = join(tempDir(t), 'agent.sock');
  const agent = await agentOn(
    t,
    answer([
      ['DATABASE_URL', SECRET, 'secret'],
      ['DEBUG', 'yes', 'config'],
      ['HOSTS', 'a, b', 'config'],
      ['SERVICE_TOKEN', 'tok', 'secret'],
      ['FLAGS', '{"beta": true}', 'config'],
      ['RATIO', '0.5', 'config'],
      ['MY_API_KEY', 'k', 'secret'],
    ]),
  );
  await agent.listenUnix(sock);
  const saved = { ...process.env };
  t.after(() => {
    for (const k of Object.keys(process.env)) delete process.env[k];
    Object.assign(process.env, saved);
  });
  Object.assign(process.env, { ESR_AGENT_SOCK: sock, ESR_ENV_FILE: '', HTTP_RETRIES: '5' });
  delete process.env.ESR_OFFLINE;
  delete process.env.ESR_AGENT_URL;

  const settings = await loadSettings(
    { project: 'shop', version: 'main' },
    {
      databaseUrl: str(),
      debug: bool({ default: false }),
      hosts: list(str(), { default: [] }),
      token: str({ variable: 'SERVICE_TOKEN' }),
      flags: json(),
      ratio: float({ default: null }),
      note: str({ default: null }),
      retries: int({ default: 3, variable: 'HTTP_RETRIES' }),
      tags: list(str(), { default: ['x'] }),
      myAPIKey: str(),
      nothing: json({ default: undefined }),
    },
  );
  assert.deepEqual(settings, {
    databaseUrl: SECRET,
    debug: true,
    hosts: ['a', 'b'],
    token: 'tok',
    flags: { beta: true },
    ratio: 0.5,
    note: null,
    retries: 5,
    tags: ['x'],
    myAPIKey: 'k',
    nothing: undefined,
  });
  assert.ok(Object.isFrozen(settings));
  assert.deepEqual(agent.requests.map((r) => r.raw), ['{"project":"shop","version":"main"}']);

  await assert.rejects(loadSettings({ project: 'shop', version: 'main' }, { missingOne: str(), debug: int() }), (e) => {
    assert.ok(e instanceof SettingsError);
    assert.deepEqual([e.code, e.missing, e.invalid], ['invalid_settings', ['MISSING_ONE'], ['DEBUG']]);
    return true;
  });
});

test('declaration errors', async () => {
  await assert.rejects(loadSettings({ version: 'main' }, {}), TypeError);
  await assert.rejects(loadSettings({ project: 'shop', version: '' }, {}), TypeError);
  await assert.rejects(loadSettings(undefined, {}), TypeError);
  await assert.rejects(loadSettings({ project: 'shop', version: 'main' }, { a: 'str' }), TypeError);
  await assert.rejects(loadSettings({ project: 'shop', version: 'main' }, null), TypeError);
  await assert.rejects(loadSettings({ project: 'shop', version: 'main', envFile: 5 }, {}), TypeError);
  assert.throws(() => str({ variable: '' }), TypeError);
  assert.throws(() => str('SERVICE_TOKEN'), TypeError);
  assert.throws(() => list(json()), TypeError);
  assert.throws(() => list(list(str())), TypeError);
  assert.throws(() => list(str({ default: 'x' })), TypeError);
  assert.throws(() => list('str'), TypeError);
});
