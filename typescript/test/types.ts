// Type-level test, compiled with `npm run typecheck` (never run): the settings
// object's type derives from the field declarations.

import { bool, float, int, json, list, loadSettings, type SettingsOf, SettingsError, str } from '../src/index.js';

type Equal<A, B> = (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2 ? true : false;
function assertType<_T extends true>(): void {}

const fields = {
  databaseUrl: str(),
  debug: bool({ default: false }),
  token: str({ variable: 'SERVICE_TOKEN' }),
  note: str({ default: null }),
  workers: int({ default: 2 }),
  port: int(),
  ratio: float({ variable: 'RATIO', default: undefined }),
  hosts: list(str(), { default: [] }),
  ports: list(int()),
  weights: list(float(), { variable: 'W' }),
  switches: list(bool(), { default: null }),
  flags: json<{ beta: boolean }>(),
  anything: json(),
  limits: json<{ burst: number } | null>({ default: null }),
};

const settings = await loadSettings({ project: 'shop', version: 'main' }, fields);

assertType<
  Equal<
    typeof settings,
    {
      readonly databaseUrl: string;
      readonly debug: boolean;
      readonly token: string;
      readonly note: string | null;
      readonly workers: number;
      readonly port: number;
      readonly ratio: number | undefined;
      readonly hosts: string[];
      readonly ports: number[];
      readonly weights: number[];
      readonly switches: boolean[] | null;
      readonly flags: { beta: boolean };
      readonly anything: unknown;
      readonly limits: { burst: number } | null;
    }
  >
>();
assertType<Equal<typeof settings, SettingsOf<typeof fields>>>();

// Inline declarations infer the same way.
const inline = await loadSettings({ project: 'shop', version: 'main', envFile: 'local.env' }, { a: str(), b: int({ default: null }) });
const a: string = inline.a;
const b: number | null = inline.b;
void a;
void b;

// @ts-expect-error settings are read-only
settings.debug = true;
// @ts-expect-error unknown field
void settings.nope;
// @ts-expect-error a string is not a number
const wrong: number = settings.databaseUrl;
void wrong;
// @ts-expect-error project and version are required
void loadSettings({ project: 'shop' }, {});
// @ts-expect-error fields are made with the builders
void loadSettings({ project: 'shop', version: 'main' }, { a: 'str' });
// @ts-expect-error a list default must be a list of the element type
void list(int(), { default: ['a'] });
// @ts-expect-error a json default must fit the declared type
void json<{ beta: boolean }>({ default: 5 });

try {
  await loadSettings({ project: 'shop', version: 'main' }, {});
} catch (e) {
  if (e instanceof SettingsError) {
    const code: 'agent_unavailable' | 'not_signed_in' | 'forbidden' | 'not_found' | 'version_mismatch' | 'server_unreachable' | 'agent_error' | 'invalid_settings' = e.code;
    const names: readonly string[] = [...e.missing, ...e.invalid];
    void code;
    void names;
  }
}
