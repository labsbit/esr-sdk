// Runs every case of every fixture file in sdk/conformance (contracts §8.6).
// The fixtures are looked up in $ESR_CONFORMANCE_DIR, ./conformance (the
// mirror repository carries a copy) and ../conformance (the monorepo).

import assert from 'node:assert/strict';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { coerce, INVALID, parseDotenv, variableName } from '../dist/core.js';
import { load, SettingsError } from '../dist/settings.js';
import { FakeAgent, runtime, tempDir } from './fake-agent.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const fixtures = [process.env.ESR_CONFORMANCE_DIR, join(root, 'conformance'), join(root, '..', 'conformance')].find((d) => d && existsSync(join(d, 'settings')));
assert.ok(fixtures, 'conformance fixtures not found');

function cases(suite) {
  const files = readdirSync(join(fixtures, suite)).filter((f) => f.endsWith('.json')).sort();
  assert.ok(files.length > 0, `no fixture files in ${suite}`);
  const all = files.flatMap((f) => JSON.parse(readFileSync(join(fixtures, suite, f), 'utf8')));
  assert.ok(all.length > 0);
  return all;
}

test('dotenv', async (t) => {
  for (const c of cases('dotenv')) {
    await t.test(c.name, () => {
      const { values, invalidLines } = parseDotenv(c.input);
      assert.deepEqual(Object.fromEntries(values), c.expect.values);
      assert.deepEqual([...values.keys()].sort(), Object.keys(c.expect.values).sort());
      assert.deepEqual(invalidLines, c.expect.invalid_lines);
    });
  }
});

test('coerce', async (t) => {
  for (const c of cases('coerce')) {
    await t.test(c.name.slice(0, 80), () => {
      const got = coerce(c.type, c.input);
      if ('error' in c.expect) {
        assert.equal(c.expect.error, 'invalid');
        assert.equal(got, INVALID);
      } else {
        assert.notEqual(got, INVALID, 'unexpectedly invalid');
        assert.deepEqual(got, c.expect.value); // strict: also tells 0 from -0
      }
    });
  }
});

test('names', async (t) => {
  for (const c of cases('names')) {
    await t.test(c.field, () => assert.equal(variableName(c.field), c.variable));
  }
});

test('settings', async (t) => {
  for (const c of cases('settings')) {
    await t.test(c.name, (t) => runSettings(t, c));
  }
});

async function runSettings(t, c) {
  const dir = tempDir(t);
  const sock = join(dir, 'agent.sock');
  let agent;
  if (c.agent !== null) {
    agent = new FakeAgent(c.agent);
    await agent.listenUnix(sock);
    t.after(() => agent.close());
  }
  const environ = { ...c.environ, ESR_AGENT_SOCK: sock, ESR_ENV_FILE: join(dir, '.env') };
  if (c.dotenv !== null) writeFileSync(environ.ESR_ENV_FILE, c.dotenv);
  const decl = {
    project: c.declaration.project,
    version: c.declaration.version,
    fields: c.declaration.fields.map((f) => ({
      name: f.name,
      type: f.type,
      variable: f.variable ?? variableName(f.name),
      hasDefault: 'default' in f,
      default: f.default,
    })),
  };
  const rt = runtime(environ);
  let values;
  let error;
  try {
    values = await load(decl, rt);
  } catch (e) {
    error = e;
  }
  const resolves = agent?.of('/v1/resolve') ?? [];
  const reports = agent?.of('/v1/overrides') ?? [];
  const warnings = rt.lines.filter((l) => l.startsWith('esr: warning: secret '));

  assert.equal(resolves.length, c.expect.agent_requests);
  for (const r of resolves) {
    assert.equal(r.method, 'POST');
    assert.equal(r.host, 'esr-agent');
    assert.deepEqual(r.body, { project: decl.project, version: decl.version });
  }

  if (c.expect.error) {
    assert.ok(error instanceof SettingsError, `expected a SettingsError, got ${error}`);
    assert.equal(error.code, c.expect.error.code);
    assert.deepEqual(error.missing, c.expect.error.missing ?? []);
    assert.deepEqual(error.invalid, c.expect.error.invalid ?? []);
    assert.deepEqual(warnings, []);
    assert.deepEqual(reports, []);
    checkMessage(c, decl, error);
    return;
  }
  if (error) throw error;
  assert.deepEqual({ ...values }, c.expect.values);
  // one warning per overridden secret, naming its source, and one report with the names
  const dotenvValues = c.dotenv !== null ? parseDotenv(c.dotenv).values : new Map();
  const wantWarnings = c.expect.secret_overrides.map((name) => {
    assert.ok(name in c.environ || dotenvValues.has(name));
    return `esr: warning: secret ${name} is overridden by ${name in c.environ ? 'the environment' : '.env'}`;
  });
  assert.deepEqual(warnings, wantWarnings);
  if (c.expect.secret_overrides.length > 0) {
    assert.equal(reports.length, 1);
    assert.deepEqual(reports[0].body, { project: decl.project, version: decl.version, fields: c.expect.secret_overrides });
  } else {
    assert.deepEqual(reports, []);
  }
}

// §8.5 "message must contain"; and never a value.
function checkMessage(c, decl, error) {
  const { message, code } = error;
  const body = c.agent?.body;
  const isObject = typeof body === 'object' && body !== null && !Array.isArray(body);
  if (code === 'agent_unavailable' || code === 'not_signed_in') assert.match(message, /run `esr login`/i);
  if (code === 'forbidden' || code === 'not_found' || code === 'version_mismatch') {
    assert.ok(message.includes(`"${decl.project}"`) && message.includes(`"${decl.version}"`), message);
  }
  if (code === 'forbidden') assert.ok(message.includes('environment "development"'), message); // the fake agent's /v1/status
  if (code === 'agent_error') {
    assert.ok(message.includes(`status ${c.agent.status}`), message);
    const agentCode = isObject && typeof body.error === 'object' && body.error !== null ? body.error.code : undefined;
    assert.ok(message.includes(typeof agentCode === 'string' && c.agent.status !== 200 ? `code "${agentCode}"` : 'code'), message);
  }
  if (code === 'invalid_settings') {
    for (const name of [...error.missing, ...error.invalid]) assert.ok(message.includes(name), message);
    const user = isObject && c.environ.ESR_OFFLINE !== '1' ? (body.missing_user_values ?? []) : [];
    assert.equal(message.includes('your own value'), user.some((n) => error.missing.includes(n)));
  }
  const agentValues = isObject && Array.isArray(body.values) ? body.values.map((v) => v?.value).filter((v) => typeof v === 'string') : [];
  for (const secret of [...agentValues, ...Object.values(c.environ)]) {
    if (secret.length >= 5 && secret !== decl.project && secret !== decl.version && !secret.endsWith('.sock')) {
      assert.ok(!message.includes(secret), 'the message contains a value');
    }
  }
}
