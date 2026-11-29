"""Reference implementation of the client-library rules in docs/contracts.md §8
(.env parsing, type coercion, field-name mapping, source precedence), and the
generator of the fixture files next to it.

    python3 sdk/conformance/reference.py

rewrites dotenv/, coerce/, names/ and settings/cases.json. Every expectation
is computed or checked by the reference functions below, so the fixtures
cannot contradict them. To add a case, add it to the lists in this file and
run it; never edit the JSON by hand. Where the prose of the contract and this
file disagree, this file is right and the prose is a bug.

Standard library only.
"""
import json, os, re, sys, math

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- reference: .env
KEY = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')

def parse_dotenv(text):
    if text.startswith('\ufeff'):
        text = text[1:]
    text = text.replace('\r\n', '\n')
    lines = text.split('\n')
    # offsets of line starts
    starts, pos = [], 0
    for l in lines:
        starts.append(pos); pos += len(l) + 1
    values, invalid = {}, []
    i = 0
    while i < len(lines):
        line = lines[i]
        lineno = i + 1
        s = line.lstrip(' \t')
        if s == '' or s.startswith('#'):
            i += 1; continue
        m = re.match(r'export[ \t]+', s)
        if m:
            s = s[m.end():]
        m = KEY.match(s)
        if not m:
            invalid.append(lineno); i += 1; continue
        key = m.group(0)
        rest = s[m.end():].lstrip(' \t')
        if not rest.startswith('='):
            invalid.append(lineno); i += 1; continue
        rest = rest[1:]
        stripped = rest.lstrip(' \t')
        if stripped[:1] in ('"', "'"):
            quote = stripped[0]
            # absolute offset of the char after the opening quote
            abs_start = starts[i] + (len(line) - len(stripped)) + 1
            j = abs_start
            out = []
            closed = False
            while j < len(text):
                c = text[j]
                if quote == '"' and c == '\\' and j + 1 < len(text):
                    n = text[j + 1]
                    esc = {'n': '\n', 'r': '\r', 't': '\t', '\\': '\\', '"': '"'}
                    out.append(esc[n] if n in esc else '\\' + n)
                    j += 2; continue
                if c == quote:
                    closed = True; break
                out.append(c); j += 1
            if not closed:
                invalid.append(lineno); i += 1; continue
            eol = text.find('\n', j)
            if eol == -1: eol = len(text)
            tail = text[j + 1:eol].lstrip(' \t')
            if tail != '' and not tail.startswith('#'):
                invalid.append(lineno); i += 1; continue
            values[key] = ''.join(out)
            # continue at the line after the one holding the closing quote
            i = text.count('\n', 0, j) + 1
            continue
        # unquoted
        cut = len(rest)
        for k, c in enumerate(rest):
            if c == '#' and k > 0 and rest[k - 1] in ' \t':
                cut = k; break
        values[key] = rest[:cut].strip(' \t')
        i += 1
    return values, invalid

# ---------------------------------------------------------------- reference: coercion
WS = ' \t\n\r'
INT = re.compile(r'[+-]?[0-9]+\Z')
FLOAT = re.compile(r'[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?\Z')
TRUE = {'1', 'true', 't', 'yes', 'y', 'on'}
FALSE = {'0', 'false', 'f', 'no', 'n', 'off'}

class Invalid(Exception): pass

def parse_json(t):
    """Strict JSON. NaN/Infinity are not JSON, and a number that does not fit
    a double (1e999, a 400-digit integer) is invalid: JavaScript and Go cannot
    represent it."""
    def const(c): raise Invalid()
    def num(x):
        v = float(x)
        if math.isinf(v): raise Invalid()
        return v
    def integer(x):
        v = int(x)
        try: float(v)
        except OverflowError: raise Invalid()
        return v
    try: return json.loads(t, parse_constant=const, parse_float=num, parse_int=integer)
    except Invalid: raise
    except Exception: raise Invalid()

def coerce(typ, s):
    if typ == 'str':
        return s
    if typ == 'int':
        t = s.strip(WS)
        if not INT.match(t): raise Invalid()
        v = int(t)
        if not (-2**63 <= v <= 2**63 - 1): raise Invalid()
        return v
    if typ == 'float':
        t = s.strip(WS)
        if not FLOAT.match(t): raise Invalid()
        v = float(t)
        if math.isinf(v) or math.isnan(v): raise Invalid()
        return v
    if typ == 'bool':
        t = s.strip(WS).lower()
        if t in TRUE: return True
        if t in FALSE: return False
        raise Invalid()
    if typ == 'json':
        return parse_json(s.strip(WS))
    m = re.match(r'list\[(str|int|float|bool)\]\Z', typ)
    if m:
        el = m.group(1)
        t = s.strip(WS)
        if t == '': return []
        if t.startswith('['):
            arr = parse_json(t)
            if not isinstance(arr, list): raise Invalid()
            out = []
            for x in arr:
                if isinstance(x, str): out.append(coerce(el, x))
                elif isinstance(x, bool):
                    if el != 'bool': raise Invalid()
                    out.append(x)
                elif isinstance(x, int):
                    if el == 'int':
                        if not (-2**63 <= x <= 2**63 - 1): raise Invalid()
                        out.append(x)
                    elif el == 'float': out.append(float(x))
                    else: raise Invalid()
                elif isinstance(x, float):
                    if el == 'float':
                        if math.isinf(x): raise Invalid()
                        out.append(x)
                    elif el == 'int' and x == int(x) and abs(x) < 2**53: out.append(int(x))
                    else: raise Invalid()
                else: raise Invalid()
            return out
        return [coerce(el, p.strip(WS)) for p in t.split(',')]
    raise ValueError(typ)

# ---------------------------------------------------------------- reference: names
def variable_name(field):
    words, cur = [], ''
    for i, c in enumerate(field):
        if c in '_-':
            if cur: words.append(cur); cur = ''
            continue
        if cur and c.isupper():
            prev = field[i - 1]
            nxt = field[i + 1] if i + 1 < len(field) else ''
            if prev.islower() or prev.isdigit() or (prev.isupper() and nxt.islower()):
                words.append(cur); cur = ''
        cur += c
    if cur: words.append(cur)
    return '_'.join(w.upper() for w in words)

# ---------------------------------------------------------------- reference: settings
AGENT_ERRORS = {'not_signed_in': 'not_signed_in', 'session_expired': 'not_signed_in', 'forbidden': 'forbidden',
                'not_found': 'not_found', 'version_mismatch': 'version_mismatch', 'server_unreachable': 'server_unreachable'}

def valid_resolve(body):
    """A usable LocalResolveResponse: an object whose `values` is an array of
    objects with string name, value and kind (unknown kinds are fine), and
    whose `missing_user_values`, if present and not null, is an array of
    strings."""
    if not isinstance(body, dict) or not isinstance(body.get('values'), list): return False
    for v in body['values']:
        if not isinstance(v, dict) or not all(isinstance(v.get(k), str) for k in ('name', 'value', 'kind')): return False
    m = body.get('missing_user_values')
    return m is None or (isinstance(m, list) and all(isinstance(x, str) for x in m))

def load_settings(case):
    decl, environ = case['declaration'], case.get('environ', {})
    agent_values, requests = {}, 0
    if environ.get('ESR_OFFLINE') != '1':
        agent = case.get('agent')
        if agent is None:
            return {'error': {'code': 'agent_unavailable'}}, 0
        requests = 1
        if agent['status'] != 200:
            body = agent.get('body')
            e = body.get('error') if isinstance(body, dict) else None
            code = e.get('code') if isinstance(e, dict) else None
            return {'error': {'code': AGENT_ERRORS.get(code, 'agent_error') if isinstance(code, str) else 'agent_error'}}, requests
        if not valid_resolve(agent.get('body')):
            return {'error': {'code': 'agent_error'}}, requests
        for v in agent['body']['values']:
            agent_values[v['name']] = v
    dot = {}
    if case.get('dotenv') is not None:
        dot, _ = parse_dotenv(case['dotenv'])
    values, missing, invalid, overrides = {}, [], [], []
    for f in decl['fields']:
        var = f.get('variable') or variable_name(f['name'])
        if var in environ: raw = environ[var]; src = 'environment'
        elif var in dot: raw = dot[var]; src = 'dotenv'
        elif var in agent_values: raw = agent_values[var]['value']; src = 'agent'
        elif 'default' in f:
            values[f['name']] = f['default']; continue
        else:
            missing.append(var); continue
        if src != 'agent' and var in agent_values and agent_values[var]['kind'] in ('secret', 'provider_token') \
                and agent_values[var]['value'] != raw:
            overrides.append(var)
        try: values[f['name']] = coerce(f['type'], raw)
        except Invalid: invalid.append(var)
    if missing or invalid:
        return {'error': {'code': 'invalid_settings', 'missing': sorted(set(missing)), 'invalid': sorted(set(invalid))}}, requests
    return {'values': values, 'secret_overrides': sorted(set(overrides))}, requests

# ---------------------------------------------------------------- cases
dotenv_cases = [
    ("basic assignments", "A=1\nB=two\n", {"A": "1", "B": "two"}, []),
    ("no trailing newline", "A=1", {"A": "1"}, []),
    ("comments and blank lines", "# comment\n\nA=1\n   # indented comment\n\t\nB=2\n", {"A": "1", "B": "2"}, []),
    ("export prefix", "export A=1\nexport\tB=2\nexportC=3\n", {"A": "1", "B": "2", "exportC": "3"}, []),
    ("whitespace around key and equals", "  A = 1  \n\tB\t=\ttwo\n", {"A": "1", "B": "two"}, []),
    ("empty value", "A=\nB=   \nC=\"\"\nD=''\n", {"A": "", "B": "", "C": "", "D": ""}, []),
    ("inline comment needs whitespace before the hash", "A=foo # bar\nB=foo#bar\nC=#x\nD= #x\nE=a\t#b\n", {"A": "foo", "B": "foo#bar", "C": "#x", "D": "", "E": "a"}, []),
    ("unquoted keeps inner spaces and trims the ends", "A=hello   world  \nB=it's\nC=say \"hi\"\n", {"A": "hello   world", "B": "it's", "C": "say \"hi\""}, []),
    ("value containing equals", "A=b=c\nURL=postgres://u:p@h/db?sslmode=disable\n", {"A": "b=c", "URL": "postgres://u:p@h/db?sslmode=disable"}, []),
    ("double quotes process escapes", "A=\"line1\\nline2\\t\\\"q\\\" \\\\ \\x \\r\"\n", {"A": "line1\nline2\t\"q\" \\ \\x \r"}, []),
    ("single quotes are literal", "A='a\\nb $HOME \"x\"'\n", {"A": "a\\nb $HOME \"x\""}, []),
    ("quoted values keep spaces and hashes", "A=\"  a # b  \"\nB=' c#d '\n", {"A": "  a # b  ", "B": " c#d "}, []),
    ("comment after a quoted value", "A=\"x\" # c\nB='y'#c\nC=\"z\"   \n", {"A": "x", "B": "y", "C": "z"}, []),
    ("text after the closing quote makes the line invalid", "A=\"x\"y\nB='x' y\nC=ok\n", {"C": "ok"}, [1, 2]),
    ("multi-line double-quoted value", "KEY=\"-----BEGIN-----\nabc\ndef\n-----END-----\"\nB=2\n", {"KEY": "-----BEGIN-----\nabc\ndef\n-----END-----", "B": "2"}, []),
    ("multi-line single-quoted value", "A='one\ntwo'\nB=2\n", {"A": "one\ntwo", "B": "2"}, []),
    ("unterminated quote invalidates only its first line", "A=\"abc\nB=2\nC='x\n", {"B": "2"}, [1, 3]),
    ("no variable interpolation", "A=${B}\nB=$A\nC=\"${A}\"\n", {"A": "${B}", "B": "$A", "C": "${A}"}, []),
    ("last duplicate wins", "A=1\nA=2\nA=3\n", {"A": "3"}, []),
    ("invalid lines are skipped and reported", "=x\n1A=x\nA B=c\njust text\nA-B=1\nGOOD=1\nA\n", {"GOOD": "1"}, [1, 2, 3, 4, 5, 7]),
    ("windows line endings", "A=1\r\nB=\"x\r\ny\"\r\nC=3\r\n", {"A": "1", "B": "x\ny", "C": "3"}, []),
    ("byte order mark", "\ufeffA=1\n", {"A": "1"}, []),
    ("keys are case-sensitive", "a=1\nA=2\n_x9=3\n", {"a": "1", "A": "2", "_x9": "3"}, []),
    ("empty file", "", {}, []),
    ("only comments", "# a\n# b", {}, []),
    ("backslash is literal in unquoted values", "A=C:\\path\\n\n", {"A": "C:\\path\\n"}, []),
    ("escaped quote does not end a double-quoted value", "A=\"a\\\"b\"\nB=\"c\\\\\"\n", {"A": "a\"b", "B": "c\\"}, []),
    ("unicode values", "A=grüße\nB=\"日本語\"\n", {"A": "grüße", "B": "日本語"}, []),
    # corners
    ("export is also a valid key", "export=1\nexport export=2\nexport B = 3\n", {"export": "2", "B": "3"}, []),
    ("export without an assignment is invalid", "export\nexport \nexport A\nEXPORT B=1\nC=1\n", {"C": "1"}, [1, 2, 3, 4]),
    ("text after the closing quote of a multi-line value", "A=\"x\ny\" z\nB=1\n", {"B": "1"}, [1, 2]),
    ("comment after the closing quote of a multi-line value", "A=\"x\ny\" # c\nB=2\n", {"A": "x\ny", "B": "2"}, []),
    ("line numbers continue after a multi-line value", "A='1\n2\n3'\nbad line\nB=2\n# c\n=x\n", {"A": "1\n2\n3", "B": "2"}, [4, 7]),
    ("line numbers with characters outside the BMP", "A=\"😀\n😀\"\nbad 😀\nB=😀 # c\n", {"A": "😀\n😀", "B": "😀"}, [3]),
    ("backslash at the very end of an unterminated value", "A=\"abc\\", {}, [1]),
    ("backslash before a line break stays in double quotes", "A=\"a\\\nb\"\n", {"A": "a\\\nb"}, []),
    ("escapes are processed once, left to right", "A=\"\\\\n \\\\\\n\"\n", {"A": "\\n \\\n"}, []),
    ("a lone carriage return is not a line break", "A=1\rB=2\nC=3\n", {"A": "1\rB=2", "C": "3"}, []),
    ("only space and tab are blanks", "\fA=1\n\u00a0B=2\nC=x\u00a0\nD=\u00a0y # c\n", {"C": "x\u00a0", "D": "\u00a0y"}, [1, 2]),
    ("hash handling in unquoted values", "A=a #b #c\nB=a# b\nC=a\t# b\nD=# b\nE=  # b\n", {"A": "a", "B": "a# b", "C": "a", "D": "# b", "E": ""}, []),
    ("second equals sign belongs to the value", "A==b\nB= = \n", {"A": "=b", "B": "="}, []),
    ("a quote inside an unquoted value is literal", "A=a\"b\nB=a'b'c\nC=x \"y # z\"\n", {"A": "a\"b", "B": "a'b'c", "C": "x \"y"}, []),
    ("an invalid duplicate does not remove the earlier value", "A=1\nA=\"2\nB=3\n", {"A": "1", "B": "3"}, [2]),
    ("the other quote character is literal inside quotes", "A=\"it's\"\nB='say \"hi\"'\nC='a\\'\n", {"A": "it's", "B": "say \"hi\"", "C": "a\\"}, []),
    ("byte order mark only at the start", "\ufeff# c\n\ufeffA=1\nB=2\n", {"B": "2"}, [2]),
]

I, OK = 'invalid', None
coerce_cases = [
    ("str", "hello", "hello"), ("str", "  padded  ", "  padded  "), ("str", "", ""),
    ("int", "42", 42), ("int", "-7", -7), ("int", "+7", 7), ("int", " 12\n", 12), ("int", "007", 7), ("int", "0", 0),
    ("int", "9007199254740991", 9007199254740991), ("int", "-9007199254740991", -9007199254740991),
    ("int", "", I), ("int", "1.0", I), ("int", "1e3", I), ("int", "1_000", I), ("int", "0x10", I), ("int", "12abc", I),
    ("int", "１２", I), ("int", "99999999999999999999", I), ("int", "- 1", I),
    ("float", "1.5", 1.5), ("float", "-0.25", -0.25), ("float", "3", 3.0), ("float", "1e3", 1000.0), ("float", "1.5E-2", 0.015),
    ("float", ".5", 0.5), ("float", "5.", 5.0), ("float", " 2.5 ", 2.5),
    ("float", "", I), ("float", "nan", I), ("float", "inf", I), ("float", "-Infinity", I), ("float", "1e999", I),
    ("float", "1,5", I), ("float", "0x1p3", I), ("float", ".", I), ("float", "1e", I),
    ("bool", "true", True), ("bool", "TRUE", True), ("bool", "True", True), ("bool", "1", True), ("bool", "t", True),
    ("bool", "yes", True), ("bool", "Y", True), ("bool", "on", True), ("bool", " true ", True),
    ("bool", "false", False), ("bool", "0", False), ("bool", "F", False), ("bool", "no", False), ("bool", "n", False), ("bool", "Off", False),
    ("bool", "", I), ("bool", "2", I), ("bool", "enabled", I), ("bool", "truee", I), ("bool", "null", I),
    ("list[str]", "a,b,c", ["a", "b", "c"]), ("list[str]", " a , b ", ["a", "b"]), ("list[str]", "", []), ("list[str]", "   ", []),
    ("list[str]", "single", ["single"]), ("list[str]", "a,,b", ["a", "", "b"]), ("list[str]", "a,", ["a", ""]),
    ("list[str]", "[\"a\", \"b,c\"]", ["a", "b,c"]), ("list[str]", "[]", []), ("list[str]", "[1]", I), ("list[str]", "[\"a\"", I),
    ("list[str]", "[null]", I), ("list[str]", "[[\"a\"]]", I),
    ("list[int]", "1,2,3", [1, 2, 3]), ("list[int]", "1, 2 ,3", [1, 2, 3]), ("list[int]", "[1, 2]", [1, 2]),
    ("list[int]", "[\"1\", 2]", [1, 2]), ("list[int]", "1,,2", I), ("list[int]", "1,a", I), ("list[int]", "[1.5]", I), ("list[int]", "[true]", I),
    ("list[float]", "1.5,2", [1.5, 2.0]), ("list[float]", "[1, 2.5]", [1.0, 2.5]), ("list[float]", "[\"x\"]", I),
    ("list[bool]", "true,0,yes", [True, False, True]), ("list[bool]", "[true, false]", [True, False]), ("list[bool]", "[1]", I),
    ("json", "{\"a\": [1, 2, {\"b\": null}]}", {"a": [1, 2, {"b": None}]}), ("json", "[1,\"two\"]", [1, "two"]),
    ("json", "\"text\"", "text"), ("json", "12", 12), ("json", "null", None), ("json", " true ", True),
    ("json", "", I), ("json", "{a:1}", I), ("json", "{\"a\":1} x", I), ("json", "NaN", I), ("json", "text", I),
    # corners
    ("str", " a\nb\t", " a\nb\t"),
    ("int", "\t\r\n5 \r\n", 5), ("int", "-0", 0), ("int", "+0", 0), ("int", "9223372036854775808", I), ("int", "-9223372036854775809", I),
    ("int", "+-1", I), ("int", "--1", I), ("int", "1 2", I), ("int", "\u00a05", I), ("int", "5\u00a0", I), ("int", "\u0665", I), ("int", "1.", I),
    ("int", "+", I), ("int", "-", I), ("int", "1e0", I), ("int", "Infinity", I),
    ("float", "+.5e+1", 5.0), ("float", "1.e2", 100.0), ("float", "-1.25e-2", -0.0125), ("float", "1e-400", 0.0), ("float", "0", 0.0),
    ("float", "1.7976931348623157e308", 1.7976931348623157e308), ("float", "\n1.5\t", 1.5), ("float", "007.50", 7.5),
    ("float", "e5", I), ("float", "1e+", I), ("float", "1.5f", I), ("float", "+inf", I), ("float", "NaN", I), ("float", "Infinity", I),
    ("float", "1_0.5", I), ("float", "1.2.3", I), ("float", "+", I), ("float", "\u00a01.5", I), ("float", "1 .5", I), ("float", "-1e999", I),
    ("bool", "YES", True), ("bool", "\tOn\r\n", True), ("bool", "T", True), ("bool", "NO", False), ("bool", "N", False), ("bool", " off ", False),
    ("bool", "tru", I), ("bool", "oui", I), ("bool", "\u00a0true", I), ("bool", "true\u00a0", I), ("bool", "t rue", I), ("bool", "01", I),
    ("bool", "-1", I), ("bool", "\"true\"", I),
    ("list[str]", ",", ["", ""]), ("list[str]", " [\"a\"] ", ["a"]), ("list[str]", "[\" a \", \"\"]", [" a ", ""]), ("list[str]", "{\"a\": 1}", ["{\"a\": 1}"]),
    ("list[str]", "a b , c\td", ["a b", "c\td"]), ("list[str]", "[\"a\"] x", I), ("list[str]", "[", I), ("list[str]", "[\"a\", 1]", I),
    ("list[str]", "[true]", I), ("list[str]", "[{}]", I), ("list[str]", "[\"a\",]", I), ("list[str]", "x[1]", ["x[1]"]),
    ("list[int]", " 1 ,\t2\n", [1, 2]), ("list[int]", "7", [7]), ("list[int]", "[]", []), ("list[int]", "[\"1\", \" 2 \"]", [1, 2]),
    ("list[int]", "[1.0, 1e2, -0]", [1, 100, 0]), ("list[int]", "[-9007199254740991]", [-9007199254740991]),
    ("list[int]", "[\"1.0\"]", I), ("list[int]", "[1e30]", I), ("list[int]", "[1e999]", I), ("list[int]", "[99999999999999999999]", I),
    ("list[int]", "[null]", I), ("list[int]", "[\"\"]", I), ("list[int]", "1,", I), ("list[int]", "[1] ,2", I), ("list[int]", "1;2", I),
    ("list[float]", "1e3, .5", [1000.0, 0.5]), ("list[float]", "[\"1.5\", 2, -0.5e1]", [1.5, 2.0, -5.0]), ("list[float]", "[1e999]", I),
    ("list[float]", "[1" + "0" * 310 + "]", I), ("list[float]", "[true]", I), ("list[float]", "[\"nan\"]", I), ("list[float]", "1.5,,2", I),
    ("list[float]", "[NaN]", I),
    ("list[bool]", "[\"yes\", false, \"OFF\"]", [True, False, False]), ("list[bool]", "t, F ,On", [True, False, True]), ("list[bool]", "[0]", I),
    ("list[bool]", "[\"maybe\"]", I), ("list[bool]", "true,", I), ("list[bool]", "[null]", I),
    ("json", "1.5e3", 1500.0), ("json", "\n {\"a\": \"\\u00e9\\n\"}\t", {"a": "é\n"}), ("json", "[]", []), ("json", "{}", {}), ("json", "false", False),
    ("json", "-0.5", -0.5), ("json", "\"\"", ""),
    ("json", "[1, 2,]", I), ("json", "'a'", I), ("json", "01", I), ("json", "Infinity", I), ("json", "-Infinity", I), ("json", "1e999", I),
    ("json", "[1" + "0" * 310 + "]", I), ("json", "\u00a0{}", I), ("json", "{\"a\": NaN}", I), ("json", "{\"a\": 1,}", I), ("json", "+1", I),
    ("json", ".5", I), ("json", "nul", I), ("json", "\"a", I), ("json", "{} {}", I), ("json", "\"tab\there\"", I),
]

name_cases = [
    ("database_url", "DATABASE_URL"), ("debug", "DEBUG"), ("DEBUG", "DEBUG"), ("DATABASE_URL", "DATABASE_URL"),
    ("databaseUrl", "DATABASE_URL"), ("DatabaseURL", "DATABASE_URL"), ("DatabaseUrl", "DATABASE_URL"),
    ("myAPIKey", "MY_API_KEY"), ("openaiApiKey", "OPENAI_API_KEY"), ("HTTPPort", "HTTP_PORT"), ("httpPort", "HTTP_PORT"),
    ("s3Bucket", "S3_BUCKET"), ("s3_bucket", "S3_BUCKET"), ("port8080", "PORT8080"), ("oauth2Token", "OAUTH2_TOKEN"),
    ("a_b__c", "A_B_C"), ("_private", "PRIVATE"), ("kebab-case-name", "KEBAB_CASE_NAME"), ("x", "X"), ("ID", "ID"),
    ("userID", "USER_ID"), ("redisURL2", "REDIS_URL2"), ("Mixed_caseName", "MIXED_CASE_NAME"),
    ("http2Server", "HTTP2_SERVER"), ("v2", "V2"), ("V2", "V2"), ("A1B2", "A1_B2"), ("ABCdef", "AB_CDEF"), ("aB", "A_B"), ("aBC", "A_BC"),
    ("IPv6Address", "I_PV6_ADDRESS"), ("--a--b_", "A_B"), ("getHTTPSUrl", "GET_HTTPS_URL"), ("JSONData", "JSON_DATA"), ("x1y", "X1Y"),
    ("X1Y", "X1_Y"), ("already_UPPER_Case", "ALREADY_UPPER_CASE"), ("aws_s3-bucketName", "AWS_S3_BUCKET_NAME"), ("Token", "TOKEN"),
    ("apiV2URL", "API_V2_URL"), ("a", "A"), ("_", ""), ("camelCase_with_snake", "CAMEL_CASE_WITH_SNAKE"),
]

def val(name, value, kind="config", env_inject=False, provider=None):
    v = {"name": name, "value": value, "kind": kind, "env_inject": env_inject}
    if provider: v["provider"] = provider
    return v

def ok(values, env="development", missing_user_values=(), cached=False):
    body = {"project": "shop", "version": "main", "environment": env,
            "values": sorted(values, key=lambda v: v["name"]), "missing_user_values": sorted(missing_user_values)}
    if cached: body["cached"] = True
    return {"status": 200, "body": body}

def err(status, code, message="…"):
    return {"status": status, "body": {"error": {"code": code, "message": message}}}

DECL = {"project": "shop", "version": "main", "fields": [
    {"name": "database_url", "type": "str"},
    {"name": "debug", "type": "bool", "default": False},
    {"name": "workers", "type": "int", "default": 2},
]}
BASE = [val("DATABASE_URL", "postgres://server/db", "secret"), val("DEBUG", "true"), val("WORKERS", "8")]

settings_cases = [
    {"name": "values come from the agent and are coerced", "declaration": DECL, "agent": ok(BASE)},
    {"name": "defaults fill what no source has", "declaration": DECL, "agent": ok([BASE[0]])},
    {"name": "values the code does not declare are ignored", "declaration": DECL, "agent": ok(BASE + [val("UNUSED", "x", "secret")])},
    {"name": "a missing required field fails and is named", "declaration": DECL, "agent": ok([BASE[1]])},
    {"name": "all problems are reported together, sorted", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "zeta", "type": "str"}, {"name": "alpha", "type": "str"}, {"name": "workers", "type": "int"},
        {"name": "debug", "type": "bool"}, {"name": "ratio", "type": "float", "default": 0.5}]},
     "agent": ok([val("WORKERS", "many"), val("DEBUG", "maybe"), val("RATIO", "0.75")])},
    {"name": ".env overrides a config value without warning", "declaration": DECL, "agent": ok(BASE), "dotenv": "DEBUG=false\nWORKERS=1\n"},
    {"name": ".env overriding a secret is allowed, warned about and reported by name", "declaration": DECL, "agent": ok(BASE),
     "dotenv": "DATABASE_URL=postgres://localhost/dev\n"},
    {"name": ".env repeating the server's secret value is not an override", "declaration": DECL, "agent": ok(BASE),
     "dotenv": "DATABASE_URL=postgres://server/db\n"},
    {"name": ".env supplies a field the server does not have", "declaration": DECL, "agent": ok([]), "dotenv": "DATABASE_URL=sqlite://\n"},
    {"name": "an empty .env value is a value", "declaration": DECL, "agent": ok(BASE), "dotenv": "DATABASE_URL=\n"},
    {"name": "an invalid override fails even though the server value is fine", "declaration": DECL, "agent": ok(BASE), "dotenv": "WORKERS=lots\n"},
    {"name": "the process environment beats .env and the agent", "declaration": DECL, "agent": ok(BASE),
     "dotenv": "WORKERS=1\nDEBUG=false\n", "environ": {"WORKERS": "16"}},
    {"name": "an environment variable overriding a secret is reported too", "declaration": DECL, "agent": ok(BASE),
     "environ": {"DATABASE_URL": "postgres://elsewhere/db"}},
    {"name": "run mode: injected variables equal the agent's values, so nothing is reported", "declaration": DECL,
     "agent": ok([val("DATABASE_URL", "postgres://server/db", "secret", True), val("DEBUG", "true", "config", True)]),
     "environ": {"DATABASE_URL": "postgres://server/db", "DEBUG": "true", "ESR_AGENT_SOCK": "/tmp/esr-run.sock"}},
    {"name": "provider variables are delivered like any value", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "openai_api_key", "type": "str"}, {"name": "openai_base_url", "type": "str"}]},
     "agent": ok([val("OPENAI_API_KEY", "esrp_abc.def", "provider_token", True, "openai"),
                  val("OPENAI_BASE_URL", "https://proxy.example/openai/v1", "provider_base_url", True, "openai")])},
    {"name": "overriding a proxy token with a real key is reported like a secret; the base URL is not", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "openai_api_key", "type": "str"}, {"name": "openai_base_url", "type": "str"}]},
     "agent": ok([val("OPENAI_API_KEY", "esrp_abc.def", "provider_token", True, "openai"),
                  val("OPENAI_BASE_URL", "https://proxy.example/openai/v1", "provider_base_url", True, "openai")]),
     "dotenv": "OPENAI_API_KEY=sk-real\nOPENAI_BASE_URL=https://api.openai.com/v1\n"},
    {"name": "field names map to variable names; an explicit variable wins", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "databaseUrl", "type": "str"}, {"name": "HTTPPort", "type": "int"}, {"name": "token", "type": "str", "variable": "SERVICE_TOKEN"}]},
     "agent": ok([val("DATABASE_URL", "x"), val("HTTP_PORT", "8080"), val("SERVICE_TOKEN", "t", "secret"), val("TOKEN", "wrong")])},
    {"name": "lists and JSON", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "hosts", "type": "list[str]"}, {"name": "ports", "type": "list[int]"}, {"name": "flags", "type": "json"},
        {"name": "empty", "type": "list[str]"}]},
     "agent": ok([val("HOSTS", "a.example, b.example"), val("PORTS", "[80, 443]"), val("FLAGS", "{\"beta\": true}"), val("EMPTY", "")])},
    {"name": "agent not running", "declaration": DECL, "agent": None, "dotenv": "DATABASE_URL=sqlite://\n"},
    {"name": "not signed in fails even if .env has everything", "declaration": DECL, "agent": err(401, "not_signed_in"),
     "dotenv": "DATABASE_URL=sqlite://\n"},
    {"name": "expired session is reported as not signed in", "declaration": DECL, "agent": err(401, "session_expired")},
    {"name": "no access to the project or environment", "declaration": DECL, "agent": err(403, "forbidden")},
    {"name": "unknown project or version", "declaration": DECL, "agent": err(404, "not_found")},
    {"name": "deployment token is for another version", "declaration": DECL, "agent": err(409, "version_mismatch")},
    {"name": "control plane unreachable", "declaration": DECL, "agent": err(503, "server_unreachable")},
    {"name": "unexpected agent answer", "declaration": DECL, "agent": err(500, "internal")},
    {"name": "offline mode never contacts the agent", "declaration": DECL, "agent": None,
     "dotenv": "DATABASE_URL=sqlite://\n", "environ": {"ESR_OFFLINE": "1", "DEBUG": "yes"}},
    {"name": "offline mode still requires required fields", "declaration": DECL, "agent": None, "environ": {"ESR_OFFLINE": "1"}},
    {"name": "ESR_OFFLINE must be exactly 1", "declaration": DECL, "agent": None, "environ": {"ESR_OFFLINE": "true"},
     "dotenv": "DATABASE_URL=sqlite://\n"},
    # corners
    {"name": "offline mode ignores a running agent", "declaration": DECL, "agent": ok(BASE),
     "environ": {"ESR_OFFLINE": "1", "DATABASE_URL": "sqlite://"}},
    {"name": "an empty ESR_OFFLINE is not offline", "declaration": DECL, "agent": ok(BASE), "environ": {"ESR_OFFLINE": ""}},
    {"name": "an empty environment variable is a value and overrides a secret", "declaration": DECL, "agent": ok(BASE),
     "environ": {"DATABASE_URL": ""}},
    {"name": "an empty value cannot be coerced to int or bool", "declaration": DECL, "agent": ok(BASE),
     "dotenv": "WORKERS=\n", "environ": {"DEBUG": ""}},
    {"name": "an empty agent value is a value and beats the default", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "greeting", "type": "str", "default": "hello"}, {"name": "hosts", "type": "list[str]", "default": ["a"]}]},
     "agent": ok([val("GREETING", ""), val("HOSTS", "")])},
    {"name": "variable lookups are case-sensitive", "declaration": DECL, "agent": ok([val("database_url", "wrong"), val("Debug", "true")]),
     "environ": {"database_url": "wrong", "workers": "64"}, "dotenv": "Database_Url=wrong\nWORKERS=3\n"},
    {"name": "defaults are used as declared, not coerced", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "note", "type": "str", "default": None}, {"name": "hosts", "type": "list[str]", "default": []},
        {"name": "flags", "type": "json", "default": {"beta": False, "limits": [1, 2]}}, {"name": "ratio", "type": "float", "default": 0.5},
        {"name": "ports", "type": "list[int]", "default": [80, 443]}, {"name": "name", "type": "str", "default": " padded "}]},
     "agent": ok([])},
    {"name": "every type from every source", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "name", "type": "str"}, {"name": "port", "type": "int"}, {"name": "ratio", "type": "float"}, {"name": "debug", "type": "bool"},
        {"name": "hosts", "type": "list[str]"}, {"name": "ports", "type": "list[int]"}, {"name": "weights", "type": "list[float]"},
        {"name": "switches", "type": "list[bool]"}, {"name": "flags", "type": "json"}]},
     "agent": ok([val("NAME", " from agent "), val("PORT", "1"), val("RATIO", "0.5"), val("HOSTS", "[\"a\", \"b\"]"), val("FLAGS", "[1, {\"a\": null}]"),
                  val("SWITCHES", "on,off")]),
     "dotenv": "PORT=8080\nRATIO=\"2.5e-1\"\nPORTS='[1, \"2\"]'\nWEIGHTS=1, .5 # comment\n",
     "environ": {"DEBUG": " Yes ", "PORT": " 9090\n"}},
    {"name": "an explicit variable name is used as given, also for the override report", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "token", "type": "str", "variable": "service.token-V2"}, {"name": "apiKey", "type": "str", "variable": "lower_case_key"}]},
     "agent": ok([val("service.token-V2", "server", "secret"), val("lower_case_key", "server", "secret"), val("API_KEY", "wrong"), val("TOKEN", "wrong")]),
     "environ": {"service.token-V2": "local"}},
    {"name": "secret overrides from both sources are reported together, sorted", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "zulu", "type": "str"}, {"name": "alpha", "type": "str"}, {"name": "mike", "type": "str"}, {"name": "kilo", "type": "str"},
        {"name": "openai_api_key", "type": "str"}]},
     "agent": ok([val("ZULU", "s1", "secret"), val("ALPHA", "s2", "secret"), val("MIKE", "s3", "secret"), val("KILO", "c", "config"),
                  val("OPENAI_API_KEY", "esrp_abc.def", "provider_token", True, "openai")]),
     "dotenv": "ZULU=local\nMIKE=s3\nKILO=local\nALPHA=ignored\n", "environ": {"ALPHA": "local", "OPENAI_API_KEY": "sk-real"}},
    {"name": "the environment hiding a .env override: only the effective source counts", "declaration": DECL, "agent": ok(BASE),
     "dotenv": "DATABASE_URL=postgres://localhost/dev\n", "environ": {"DATABASE_URL": "postgres://server/db"}},
    {"name": "two fields on one variable are reported once", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "database_url", "type": "str"}, {"name": "dsn", "type": "str", "variable": "DATABASE_URL"},
        {"name": "port", "type": "int"}, {"name": "port_text", "type": "str", "variable": "PORT"},
        {"name": "a", "type": "str", "variable": "GONE"}, {"name": "b", "type": "int", "variable": "GONE"}]},
     "agent": ok([val("DATABASE_URL", "server", "secret"), val("PORT", "80")]), "dotenv": "DATABASE_URL=local\n"},
    {"name": "two fields on one variable, both present", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "database_url", "type": "str"}, {"name": "dsn", "type": "str", "variable": "DATABASE_URL"},
        {"name": "port", "type": "int"}, {"name": "port_text", "type": "str", "variable": "PORT"}]},
     "agent": ok([val("DATABASE_URL", "server", "secret"), val("PORT", "80")]), "dotenv": "DATABASE_URL=local\n"},
    {"name": "two fields on one variable, one of them invalid", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "port", "type": "int"}, {"name": "port_text", "type": "str", "variable": "PORT"}, {"name": "port_flag", "type": "bool", "variable": "PORT"}]},
     "agent": ok([val("PORT", "eighty")])},
    {"name": "a secret override is not reported when loading fails", "declaration": DECL, "agent": ok(BASE),
     "dotenv": "DATABASE_URL=local\nWORKERS=many\n"},
    {"name": "a user-specific secret the user has not set is missing", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "database_url", "type": "str"}, {"name": "stripe_key", "type": "str"}, {"name": "sentry_dsn", "type": "str", "default": ""},
        {"name": "other", "type": "str"}]},
     "agent": ok([BASE[0]], missing_user_values=["STRIPE_KEY", "SENTRY_DSN", "NOT_DECLARED"])},
    {"name": "a missing user-specific secret can be supplied by .env", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "stripe_key", "type": "str"}]},
     "agent": ok([], missing_user_values=["STRIPE_KEY"]), "dotenv": "STRIPE_KEY=sk_test\n"},
    {"name": "cached deployment config: secrets are absent, so a required secret fails", "declaration": DECL,
     "agent": ok([BASE[1], BASE[2]], env="production", cached=True)},
    {"name": "cached deployment config is enough when only config is declared", "declaration": {"project": "shop", "version": "main", "fields": [
        {"name": "debug", "type": "bool"}, {"name": "workers", "type": "int"}]},
     "agent": ok([BASE[1], BASE[2]], env="production", cached=True)},
    {"name": "an unknown value kind is delivered and never counts as a secret", "declaration": DECL,
     "agent": ok([val("DATABASE_URL", "x", "future_kind"), val("DEBUG", "true", "another_kind")]), "dotenv": "DATABASE_URL=y\n"},
    {"name": "no declared fields still asks the agent", "declaration": {"project": "shop", "version": "main", "fields": []}, "agent": ok(BASE)},
    {"name": "no declared fields still fail without an agent", "declaration": {"project": "shop", "version": "main", "fields": []}, "agent": None},
    {"name": "project and version are sent as declared", "declaration": {"project": "web-shop_2", "version": "release/2026.11", "fields": [
        {"name": "debug", "type": "bool"}]}, "agent": ok([BASE[1]])},
    {"name": "invalid .env lines are skipped, the rest is used", "declaration": DECL, "agent": ok(BASE),
     "dotenv": "this is not valid\nWORKERS=4\nDEBUG=\"false\nDATABASE_URL = 'postgres://localhost/dev' # mine\n"},
    {"name": "link token rejected", "declaration": DECL, "agent": err(401, "invalid_link_token")},
    {"name": "bad request is an agent error", "declaration": DECL, "agent": err(400, "bad_request")},
    {"name": "the code decides, not the status", "declaration": DECL, "agent": err(500, "forbidden")},
    {"name": "error answer without an envelope", "declaration": DECL, "agent": {"status": 502, "body": {}}},
    {"name": "error answer that is not an object", "declaration": DECL, "agent": {"status": 502, "body": "Bad Gateway"}},
    {"name": "error answer with a malformed envelope", "declaration": DECL, "agent": {"status": 403, "body": {"error": "forbidden"}}},
    {"name": "error answer with a non-string code", "declaration": DECL, "agent": {"status": 403, "body": {"error": {"code": 403}}}},
    {"name": "an error envelope with status 200 is malformed", "declaration": DECL, "agent": err(200, "not_signed_in")},
    {"name": "success status other than 200 is an agent error", "declaration": DECL, "agent": {"status": 201, "body": ok(BASE)["body"]}},
    {"name": "malformed answer: not an object", "declaration": DECL, "agent": {"status": 200, "body": [1, 2]}, "dotenv": "DATABASE_URL=sqlite://\n"},
    {"name": "malformed answer: values is not an array", "declaration": DECL, "agent": {"status": 200, "body": {"values": {"DEBUG": "true"}}}},
    {"name": "malformed answer: a value is not a string", "declaration": DECL, "agent": {"status": 200, "body": {"values": [
        {"name": "WORKERS", "value": 8, "kind": "config"}]}}},
    {"name": "malformed answer: a value without kind", "declaration": DECL, "agent": {"status": 200, "body": {"values": [
        {"name": "DATABASE_URL", "value": "x"}]}}},
    {"name": "malformed answer: missing_user_values is not an array of strings", "declaration": DECL, "agent": {"status": 200, "body": {
        "values": [], "missing_user_values": [1]}}},
    {"name": "a minimal answer is enough", "declaration": DECL, "agent": {"status": 200, "body": {"values": [
        {"name": "DATABASE_URL", "value": "x", "kind": "secret"}], "missing_user_values": None}}},
]

# ---------------------------------------------------------------- write + verify
def dump(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write('\n')

out = []
for name, text, values, invalid in dotenv_cases:
    got = parse_dotenv(text)
    assert got == (values, invalid), (name, got)
    out.append({"name": name, "input": text, "expect": {"values": values, "invalid_lines": invalid}})
dump(f'{OUT}/dotenv/cases.json', out)

out = []
for typ, text, want in coerce_cases:
    try: got = coerce(typ, text)
    except Invalid: got = I
    assert got == want and type(got) == type(want), (typ, text, got, want)
    case = {"name": f"{typ}: {json.dumps(text, ensure_ascii=False)}", "type": typ, "input": text}
    case["expect"] = {"error": "invalid"} if want == I and isinstance(want, str) and typ != 'str' else {"value": want}
    out.append(case)
dump(f'{OUT}/coerce/cases.json', out)

out = []
for field, want in name_cases:
    assert variable_name(field) == want, (field, variable_name(field))
    out.append({"field": field, "variable": want})
dump(f'{OUT}/names/cases.json', out)

out = []
for c in settings_cases:
    expect, requests = load_settings(c)
    full = {"name": c["name"], "declaration": c["declaration"], "environ": c.get("environ", {}),
            "dotenv": c.get("dotenv"), "agent": c["agent"]}
    expect["agent_requests"] = requests
    full["expect"] = expect
    out.append(full)
dump(f'{OUT}/settings/cases.json', out)
print(len(dotenv_cases), len(coerce_cases), len(name_cases), len(settings_cases))
