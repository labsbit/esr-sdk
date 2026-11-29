// The declaration idiom (docs/contracts.md §8.1): field builders whose types
// make up the type of the loaded settings object.

import { type FieldType, type ScalarType, variableName } from './core.js';
import { type FieldSpec, load } from './settings.js';

const FIELD: unique symbol = Symbol('esr.field');

/** A declared field delivering a `T`. Made by str(), int(), float(), bool(), list() and json(). */
export interface Field<T> {
  readonly type: FieldType;
  readonly variable?: string;
  readonly hasDefault: boolean;
  readonly default?: unknown;
  /** Type-level only: what the field delivers. */
  readonly _value?: T;
  readonly [FIELD]: true;
}

export interface FieldOptions<D = never> {
  /** The variable to read instead of the one derived from the field name. */
  variable?: string;
  /** Used, as declared, when no source has the variable. Makes the field optional. */
  default?: D;
}

function make<T>(type: FieldType, options: FieldOptions<unknown> | undefined): Field<T> {
  if (options !== undefined && (typeof options !== 'object' || options === null)) {
    throw new TypeError('esr: field options must be an object like { default: …, variable: "…" }');
  }
  const variable = options?.variable;
  if (variable !== undefined && (typeof variable !== 'string' || variable === '')) {
    throw new TypeError('esr: the variable of a field must be a non-empty string');
  }
  const hasDefault = options !== undefined && Object.hasOwn(options, 'default');
  return Object.freeze({
    type,
    hasDefault,
    ...(variable !== undefined ? { variable } : {}),
    ...(hasDefault ? { default: options.default } : {}),
    [FIELD]: true as const,
  });
}

/** A string, taken as it is. */
export function str<D = never>(options?: FieldOptions<D>): Field<string | NoInfer<D>> {
  return make('str', options);
}

/** An integer (`[+-]?[0-9]+`, within ±(2^53−1)). */
export function int<D = never>(options?: FieldOptions<D>): Field<number | NoInfer<D>> {
  return make('int', options);
}

/** A finite decimal number. */
export function float<D = never>(options?: FieldOptions<D>): Field<number | NoInfer<D>> {
  return make('float', options);
}

/** `1 true t yes y on` / `0 false f no n off`, in any case. */
export function bool<D = never>(options?: FieldOptions<D>): Field<boolean | NoInfer<D>> {
  return make('bool', options);
}

/**
 * A list of str, int, float or bool: `a,b,c` or a JSON array.
 *
 *     hosts: list(str(), { default: [] })
 */
export function list<T>(element: Field<T>, options?: { variable?: string; default?: readonly T[] }): Field<T[]>;
export function list<T>(element: Field<T>, options: { variable?: string; default: null }): Field<T[] | null>;
export function list<T>(element: Field<T>, options?: FieldOptions<unknown>): Field<T[] | null> {
  if (!isField(element) || element.type.startsWith('list') || element.type === 'json' || element.hasDefault || element.variable !== undefined) {
    throw new TypeError('esr: list() takes a plain element type: list(str()), list(int()), list(float()) or list(bool())');
  }
  return make(`list[${element.type as ScalarType}]`, options);
}

/**
 * Any JSON value. The type parameter says what the application expects; it is
 * not checked.
 *
 *     flags: json<{ beta: boolean }>()
 */
export function json<T = unknown>(options?: FieldOptions<T>): Field<T> {
  return make('json', options);
}

function isField(v: unknown): v is Field<unknown> {
  return typeof v === 'object' && v !== null && (v as { [FIELD]?: unknown })[FIELD] === true;
}

/** Project and version are constants in the code; the environment never is. */
export interface Declaration {
  /** Project slug. */
  project: string;
  /** Version name. */
  version: string;
  /** Path of the .env file instead of `.env` in the working directory. ESR_ENV_FILE still wins. */
  envFile?: string;
}

export type Fields = Readonly<Record<string, Field<unknown>>>;

/** The settings object a set of field declarations loads into. */
export type SettingsOf<F extends Fields> = { readonly [K in keyof F]: F[K] extends Field<infer T> ? T : never };

/** Turns a declaration into what the loader works with; throws TypeError if it is wrong. */
export function specsOf(fields: Fields): FieldSpec[] {
  if (typeof fields !== 'object' || fields === null) throw new TypeError('esr: loadSettings needs an object of fields');
  return Object.entries(fields).map(([name, field]) => {
    if (!isField(field)) {
      throw new TypeError(`esr: field ${name} must be declared with str(), int(), float(), bool(), list() or json()`);
    }
    return {
      name,
      type: field.type,
      variable: field.variable ?? variableName(name),
      hasDefault: field.hasDefault,
      ...(field.hasDefault ? { default: field.default } : {}),
    };
  });
}

/**
 * Loads the settings once, at start. Values come, per field, from the first
 * source that has its variable: the process environment, the .env file, the
 * esr agent, the default. Rejects with one SettingsError naming every problem
 * and saying what to do.
 *
 *     const settings = await loadSettings({ project: 'shop', version: 'main' }, {
 *       databaseUrl: str(),
 *       debug: bool({ default: false }),
 *       token: str({ variable: 'SERVICE_TOKEN' }),
 *     });
 */
export async function loadSettings<const F extends Fields>(declaration: Declaration, fields: F): Promise<SettingsOf<F>> {
  if (typeof declaration !== 'object' || declaration === null) {
    throw new TypeError('esr: loadSettings needs { project, version } as its first argument');
  }
  const { project, version, envFile } = declaration;
  if (typeof project !== 'string' || project === '' || typeof version !== 'string' || version === '') {
    throw new TypeError('esr: the declaration must name its project and version: { project: "…", version: "…" }');
  }
  if (envFile !== undefined && typeof envFile !== 'string') throw new TypeError('esr: envFile must be a string');
  const values = await load({ project, version, envFile, fields: specsOf(fields) });
  return Object.freeze({ ...values }) as SettingsOf<F>;
}
