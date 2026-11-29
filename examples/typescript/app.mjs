// Example app: typed settings from env-plane. In a TypeScript project the same
// code gives `settings` the type { databaseUrl: string; debug: boolean; hosts: string[]; token: string }.
//
//   esr login          # once per day; starts the agent
//   npm install && node app.mjs
//
// or, without an agent (tests, CI):
//
//   ESR_OFFLINE=1 DATABASE_URL=sqlite:// SERVICE_TOKEN=x node app.mjs

import { bool, list, loadSettings, SettingsError, str } from '@labsbit/esr';

let settings;
try {
  settings = await loadSettings(
    { project: 'shop', version: 'main' },
    {
      databaseUrl: str(),
      debug: bool({ default: false }),
      hosts: list(str(), { default: [] }),
      token: str({ variable: 'SERVICE_TOKEN' }),
    },
  );
} catch (e) {
  if (!(e instanceof SettingsError)) throw e;
  console.error(e.message); // says what is wrong and what to do; never a value
  process.exit(1);
}

// Never print secrets; this only shows that they arrived.
const set = (v) => (v === '' ? 'empty' : 'set');
console.log(`shop/main loaded: debug=${settings.debug} hosts=${settings.hosts.join(',')} database_url=${set(settings.databaseUrl)} token=${set(settings.token)}`);
