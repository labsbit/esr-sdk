// Pure rules of docs/contracts.md §8: variable names (§8.1), the .env format
// (§8.3) and type coercion (§8.4). No I/O. The fixtures in sdk/conformance
// decide what is right; the other libraries implement exactly the same rules.

// ---------------------------------------------------------------- names (§8.1)

const isUpper = (c: string | undefined): boolean => c !== undefined && c >= 'A' && c <= 'Z';
const isLower = (c: string | undefined): boolean => c !== undefined && c >= 'a' && c <= 'z';
const isDigit = (c: string | undefined): boolean => c !== undefined && c >= '0' && c <= '9';

/**
 * `database_url`, `databaseUrl` and `DatabaseURL` are all `DATABASE_URL`.
 * Only ASCII letters take part in word splitting and upper-casing; anything
 * else is kept as it is (give such fields an explicit variable name).
 */
export function variableName(field: string): string {
  const words: string[] = [];
  let cur = '';
  for (let i = 0; i < field.length; i++) {
    let c = field[i] as string;
    if (c === '_' || c === '-') {
      if (cur !== '') {
        words.push(cur);
        cur = '';
      }
      continue;
    }
    if (cur !== '' && isUpper(c)) {
      const prev = field[i - 1];
      if (isLower(prev) || isDigit(prev) || (isUpper(prev) && isLower(field[i + 1]))) {
        words.push(cur);
        cur = '';
      }
    }
    if (isLower(c)) c = String.fromCharCode(c.charCodeAt(0) - 32);
    cur += c;
  }
  if (cur !== '') words.push(cur);
  return words.join('_');
}

// ---------------------------------------------------------------- .env (§8.3)

const isBlank = (c: string | undefined): boolean => c === ' ' || c === '\t';

function stripLeft(s: string): string {
  let i = 0;
  while (isBlank(s[i])) i++;
  return s.slice(i);
}

function stripBlanks(s: string): string {
  let start = 0;
  let end = s.length;
  while (start < end && isBlank(s[start])) start++;
  while (end > start && isBlank(s[end - 1])) end--;
  return s.slice(start, end);
}

const KEY = /^[A-Za-z_][A-Za-z0-9_]*/;
const EXPORT = /^export[ \t]+/;
const ESCAPES: Record<string, string> = { n: '\n', r: '\r', t: '\t', '\\': '\\', '"': '"' };

export interface Dotenv {
  values: Map<string, string>;
  /** 1-based numbers of the invalid lines. */
  invalidLines: number[];
}

export function parseDotenv(input: string): Dotenv {
  let text = input;
  if (text.startsWith('\ufeff')) text = text.slice(1);
  text = text.replaceAll('\r\n', '\n');
  const lines = text.split('\n');
  const starts: number[] = [];
  let pos = 0;
  for (const line of lines) {
    starts.push(pos);
    pos += line.length + 1;
  }
  const values = new Map<string, string>();
  const invalidLines: number[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] as string;
    const lineno = i + 1;
    let s = stripLeft(line);
    if (s === '' || s.startsWith('#')) {
      i++;
      continue;
    }
    s = s.replace(EXPORT, '');
    const m = KEY.exec(s);
    if (m === null) {
      invalidLines.push(lineno);
      i++;
      continue;
    }
    const key = m[0];
    let rest = stripLeft(s.slice(key.length));
    if (!rest.startsWith('=')) {
      invalidLines.push(lineno);
      i++;
      continue;
    }
    rest = rest.slice(1);
    const stripped = stripLeft(rest);
    const quote = stripped[0];
    if (quote === '"' || quote === "'") {
      // Offset in `text` of the character behind the opening quote.
      let j = (starts[i] as number) + (line.length - stripped.length) + 1;
      let out = '';
      let closed = false;
      while (j < text.length) {
        const c = text[j] as string;
        if (quote === '"' && c === '\\' && j + 1 < text.length) {
          const n = text[j + 1] as string;
          out += Object.hasOwn(ESCAPES, n) ? ESCAPES[n] : '\\' + n;
          j += 2;
          continue;
        }
        if (c === quote) {
          closed = true;
          break;
        }
        out += c;
        j++;
      }
      if (!closed) {
        invalidLines.push(lineno);
        i++;
        continue;
      }
      let eol = text.indexOf('\n', j);
      if (eol === -1) eol = text.length;
      const tail = stripLeft(text.slice(j + 1, eol));
      if (tail !== '' && !tail.startsWith('#')) {
        invalidLines.push(lineno);
        i++;
        continue;
      }
      values.set(key, out);
      let breaks = 0; // the line after the closing quote
      for (let k = text.indexOf('\n'); k !== -1 && k < j; k = text.indexOf('\n', k + 1)) breaks++;
      i = breaks + 1;
      continue;
    }
    let cut = rest.length;
    for (let k = 1; k < rest.length; k++) {
      if (rest[k] === '#' && isBlank(rest[k - 1])) {
        cut = k;
        break;
      }
    }
    values.set(key, stripBlanks(rest.slice(0, cut)));
    i++;
  }
  return { values, invalidLines };
}

// ---------------------------------------------------------------- coercion (§8.4)

export type ScalarType = 'str' | 'int' | 'float' | 'bool';
export type FieldType = ScalarType | `list[${ScalarType}]` | 'json';

/** Returned by coerce when the string does not fit the type. */
export const INVALID: unique symbol = Symbol('invalid');

const INT = /^[+-]?[0-9]+$/;
const FLOAT = /^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$/;
const TRUE = new Set(['1', 'true', 't', 'yes', 'y', 'on']);
const FALSE = new Set(['0', 'false', 'f', 'no', 'n', 'off']);

/** Removes space, tab, CR and LF at both ends (not what String.trim removes). */
function trim(s: string): string {
  const ws = (c: string | undefined): boolean => c === ' ' || c === '\t' || c === '\n' || c === '\r';
  let start = 0;
  let end = s.length;
  while (start < end && ws(s[start])) start++;
  while (end > start && ws(s[end - 1])) end--;
  return s.slice(start, end);
}

function coerceInt(s: string): number | typeof INVALID {
  const t = trim(s);
  if (!INT.test(t)) return INVALID;
  const n = Number(t);
  // JavaScript numbers are exact only up to ±(2^53−1); beyond that is invalid here.
  if (!Number.isSafeInteger(n)) return INVALID;
  return n === 0 ? 0 : n; // no negative zero
}

function coerceFloat(s: string): number | typeof INVALID {
  const t = trim(s);
  if (!FLOAT.test(t)) return INVALID;
  const n = Number(t);
  return Number.isFinite(n) ? n : INVALID;
}

function coerceBool(s: string): boolean | typeof INVALID {
  const t = trim(s).toLowerCase();
  if (TRUE.has(t)) return true;
  if (FALSE.has(t)) return false;
  return INVALID;
}

function allFinite(v: unknown): boolean {
  if (typeof v === 'number') return Number.isFinite(v);
  if (Array.isArray(v)) return v.every(allFinite);
  if (typeof v === 'object' && v !== null) return Object.values(v).every(allFinite);
  return true;
}

/** Strict JSON; numbers that do not fit a double are invalid. */
function parseJson(t: string): unknown {
  try {
    const v: unknown = JSON.parse(t);
    return allFinite(v) ? v : INVALID;
  } catch {
    return INVALID; // SyntaxError, or RangeError on absurd nesting
  }
}

function coerceScalar(type: ScalarType, s: string): unknown {
  switch (type) {
    case 'str':
      return s;
    case 'int':
      return coerceInt(s);
    case 'float':
      return coerceFloat(s);
    case 'bool':
      return coerceBool(s);
  }
}

function coerceJsonElement(el: ScalarType, x: unknown): unknown {
  if (typeof x === 'string') return coerceScalar(el, x);
  if (typeof x === 'boolean') return el === 'bool' ? x : INVALID;
  if (typeof x === 'number') {
    if (el === 'float') return x; // finite: parseJson checked
    if (el === 'int' && Number.isSafeInteger(x)) return x === 0 ? 0 : x;
  }
  return INVALID;
}

/** Coerces the string to the type; returns INVALID if it does not fit. */
export function coerce(type: FieldType, s: string): unknown {
  switch (type) {
    case 'str':
    case 'int':
    case 'float':
    case 'bool':
      return coerceScalar(type, s);
    case 'json':
      return parseJson(trim(s));
    case 'list[str]':
    case 'list[int]':
    case 'list[float]':
    case 'list[bool]': {
      const el = type.slice(5, -1) as ScalarType;
      const t = trim(s);
      if (t === '') return [];
      let out: unknown[];
      if (t.startsWith('[')) {
        const arr = parseJson(t);
        if (!Array.isArray(arr)) return INVALID;
        out = arr.map((x) => coerceJsonElement(el, x));
      } else {
        out = t.split(',').map((part) => coerceScalar(el, trim(part)));
      }
      return out.includes(INVALID) ? INVALID : out;
    }
    default:
      throw new TypeError(`esr: unknown field type ${String(type)}`);
  }
}
