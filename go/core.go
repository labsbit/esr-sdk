package esr

// Pure rules of docs/contracts.md §8: variable names (§8.1), the .env format
// (§8.3) and type coercion (§8.4). No I/O. The fixtures in sdk/conformance
// decide what is right; the other libraries implement exactly the same rules.

import (
	"bytes"
	"encoding/json"
	"errors"
	"math"
	"regexp"
	"strconv"
	"strings"
)

// ---------------------------------------------------------------- names (§8.1)

func isUpper(c byte) bool { return c >= 'A' && c <= 'Z' }
func isLower(c byte) bool { return c >= 'a' && c <= 'z' }
func isDigit(c byte) bool { return c >= '0' && c <= '9' }

// variableName maps a field name to its variable name: database_url,
// databaseUrl and DatabaseURL are all DATABASE_URL. Only ASCII letters take
// part in word splitting and upper-casing; other characters are kept.
func variableName(field string) string {
	var words []string
	cur := make([]byte, 0, len(field))
	for i := 0; i < len(field); i++ {
		c := field[i]
		if c == '_' || c == '-' {
			if len(cur) > 0 {
				words = append(words, string(cur))
				cur = cur[:0]
			}
			continue
		}
		if len(cur) > 0 && isUpper(c) {
			prev := field[i-1]
			nextLower := i+1 < len(field) && isLower(field[i+1])
			if isLower(prev) || isDigit(prev) || (isUpper(prev) && nextLower) {
				words = append(words, string(cur))
				cur = cur[:0]
			}
		}
		if isLower(c) {
			c -= 'a' - 'A'
		}
		cur = append(cur, c)
	}
	if len(cur) > 0 {
		words = append(words, string(cur))
	}
	return strings.Join(words, "_")
}

// ---------------------------------------------------------------- .env (§8.3)

const blank = " \t"

func isKeyStart(c byte) bool { return c == '_' || isUpper(c) || isLower(c) }

// parseDotenv returns the values and the 1-based numbers of the invalid lines.
func parseDotenv(text string) (map[string]string, []int) {
	text = strings.TrimPrefix(text, "\ufeff")
	text = strings.ReplaceAll(text, "\r\n", "\n")
	lines := strings.Split(text, "\n")
	starts := make([]int, len(lines))
	pos := 0
	for i, l := range lines {
		starts[i] = pos
		pos += len(l) + 1
	}
	values := map[string]string{}
	invalid := []int{}
	for i := 0; i < len(lines); {
		line := lines[i]
		lineno := i + 1
		s := strings.TrimLeft(line, blank)
		if s == "" || s[0] == '#' {
			i++
			continue
		}
		if strings.HasPrefix(s, "export") {
			if t := strings.TrimLeft(s[len("export"):], blank); len(t) < len(s)-len("export") {
				s = t
			}
		}
		k := 0
		if len(s) > 0 && isKeyStart(s[0]) {
			k = 1
			for k < len(s) && (isKeyStart(s[k]) || isDigit(s[k])) {
				k++
			}
		}
		if k == 0 {
			invalid = append(invalid, lineno)
			i++
			continue
		}
		key := s[:k]
		rest := strings.TrimLeft(s[k:], blank)
		if !strings.HasPrefix(rest, "=") {
			invalid = append(invalid, lineno)
			i++
			continue
		}
		rest = rest[1:]
		stripped := strings.TrimLeft(rest, blank)
		if stripped != "" && (stripped[0] == '"' || stripped[0] == '\'') {
			quote := stripped[0]
			// Offset in text of the character behind the opening quote.
			j := starts[i] + (len(line) - len(stripped)) + 1
			var out []byte
			closed := false
			for j < len(text) {
				c := text[j]
				if quote == '"' && c == '\\' && j+1 < len(text) {
					switch n := text[j+1]; n {
					case 'n':
						out = append(out, '\n')
					case 'r':
						out = append(out, '\r')
					case 't':
						out = append(out, '\t')
					case '\\', '"':
						out = append(out, n)
					default:
						out = append(out, '\\', n)
					}
					j += 2
					continue
				}
				if c == quote {
					closed = true
					break
				}
				out = append(out, c)
				j++
			}
			if !closed {
				invalid = append(invalid, lineno)
				i++
				continue
			}
			eol := strings.IndexByte(text[j:], '\n')
			if eol == -1 {
				eol = len(text)
			} else {
				eol += j
			}
			tail := strings.TrimLeft(text[j+1:eol], blank)
			if tail != "" && tail[0] != '#' {
				invalid = append(invalid, lineno)
				i++
				continue
			}
			values[key] = string(out)
			i = strings.Count(text[:j], "\n") + 1 // the line after the closing quote
			continue
		}
		cut := len(rest)
		for p := 1; p < len(rest); p++ {
			if rest[p] == '#' && (rest[p-1] == ' ' || rest[p-1] == '\t') {
				cut = p
				break
			}
		}
		values[key] = strings.Trim(rest[:cut], blank)
		i++
	}
	return values, invalid
}

// ---------------------------------------------------------------- coercion (§8.4)

// Field types, as named in the contract and the fixtures.
const (
	typeStr       = "str"
	typeInt       = "int"
	typeFloat     = "float"
	typeBool      = "bool"
	typeListStr   = "list[str]"
	typeListInt   = "list[int]"
	typeListFloat = "list[float]"
	typeListBool  = "list[bool]"
	typeJSON      = "json"
)

const trimSet = " \t\n\r"

var floatRE = regexp.MustCompile(`^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?$`)

func coerceInt(s string) (int64, bool) {
	t := strings.Trim(s, trimSet)
	digits := t
	if digits != "" && (digits[0] == '+' || digits[0] == '-') {
		digits = digits[1:]
	}
	if digits == "" {
		return 0, false
	}
	for i := 0; i < len(digits); i++ {
		if !isDigit(digits[i]) {
			return 0, false
		}
	}
	v, err := strconv.ParseInt(t, 10, 64)
	return v, err == nil
}

func parseFinite(t string) (float64, bool) {
	f, err := strconv.ParseFloat(t, 64)
	if err != nil && !errors.Is(err, strconv.ErrRange) {
		return 0, false
	}
	if math.IsInf(f, 0) || math.IsNaN(f) {
		return 0, false
	}
	return f, true
}

func coerceFloat(s string) (float64, bool) {
	t := strings.Trim(s, trimSet)
	if !floatRE.MatchString(t) {
		return 0, false
	}
	return parseFinite(t)
}

func coerceBool(s string) (bool, bool) {
	switch strings.ToLower(strings.Trim(s, trimSet)) {
	case "1", "true", "t", "yes", "y", "on":
		return true, true
	case "0", "false", "f", "no", "n", "off":
		return false, true
	}
	return false, false
}

// coerceJSON decodes any JSON value into dst (a pointer). Numbers that do
// not fit a double are invalid, as are NaN and Infinity (they are not JSON).
func coerceJSON(s string, dst any) bool {
	t := strings.Trim(s, trimSet)
	if t == "" {
		return false
	}
	var probe any
	if json.Unmarshal([]byte(t), &probe) != nil { // strict validity, whatever dst accepts
		return false
	}
	return json.Unmarshal([]byte(t), dst) == nil
}

// listElements splits a list value into its elements: JSON array elements
// (raw) or comma-separated parts (trimmed). ok is false for a broken array.
func listElements(s string) (parts []string, raw []json.RawMessage, ok bool) {
	t := strings.Trim(s, trimSet)
	if t == "" {
		return nil, nil, true
	}
	if t[0] != '[' {
		parts = strings.Split(t, ",")
		for i := range parts {
			parts[i] = strings.Trim(parts[i], trimSet)
		}
		return parts, nil, true
	}
	if json.Unmarshal([]byte(t), &raw) != nil {
		return nil, nil, false
	}
	if raw == nil {
		raw = []json.RawMessage{}
	}
	return nil, raw, true
}

// jsonString returns the string if the raw JSON element is one.
func jsonString(raw json.RawMessage) (string, bool) {
	raw = bytes.TrimSpace(raw)
	if len(raw) == 0 || raw[0] != '"' {
		return "", false
	}
	var s string
	if json.Unmarshal(raw, &s) != nil {
		return "", false
	}
	return s, true
}

func isJSONNumber(raw []byte) bool {
	return len(raw) > 0 && (raw[0] == '-' || isDigit(raw[0]))
}

func coerceListStr(s string) ([]string, bool) {
	parts, raw, ok := listElements(s)
	if !ok {
		return nil, false
	}
	if raw == nil {
		if parts == nil {
			parts = []string{}
		}
		return parts, true
	}
	out := make([]string, 0, len(raw))
	for _, r := range raw {
		v, ok := jsonString(r)
		if !ok {
			return nil, false
		}
		out = append(out, v)
	}
	return out, true
}

func coerceListInt(s string) ([]int64, bool) {
	parts, raw, ok := listElements(s)
	if !ok {
		return nil, false
	}
	out := make([]int64, 0, len(parts)+len(raw))
	for _, p := range parts {
		v, ok := coerceInt(p)
		if !ok {
			return nil, false
		}
		out = append(out, v)
	}
	for _, r := range raw {
		r = bytes.TrimSpace(r)
		var v int64
		if str, isStr := jsonString(r); isStr {
			if v, ok = coerceInt(str); !ok {
				return nil, false
			}
		} else if isJSONNumber(r) {
			// A JSON number counts if it is integral: 2, 2.0, 2e0.
			if i, err := strconv.ParseInt(string(r), 10, 64); err == nil {
				v = i
			} else if f, ok := parseFinite(string(r)); ok && f == math.Trunc(f) && math.Abs(f) < 1<<53 {
				v = int64(f)
			} else {
				return nil, false
			}
		} else {
			return nil, false
		}
		out = append(out, v)
	}
	return out, true
}

func coerceListFloat(s string) ([]float64, bool) {
	parts, raw, ok := listElements(s)
	if !ok {
		return nil, false
	}
	out := make([]float64, 0, len(parts)+len(raw))
	for _, p := range parts {
		v, ok := coerceFloat(p)
		if !ok {
			return nil, false
		}
		out = append(out, v)
	}
	for _, r := range raw {
		r = bytes.TrimSpace(r)
		var v float64
		if str, isStr := jsonString(r); isStr {
			v, ok = coerceFloat(str)
		} else if isJSONNumber(r) {
			v, ok = parseFinite(string(r))
		} else {
			ok = false
		}
		if !ok {
			return nil, false
		}
		out = append(out, v)
	}
	return out, true
}

func coerceListBool(s string) ([]bool, bool) {
	parts, raw, ok := listElements(s)
	if !ok {
		return nil, false
	}
	out := make([]bool, 0, len(parts)+len(raw))
	for _, p := range parts {
		v, ok := coerceBool(p)
		if !ok {
			return nil, false
		}
		out = append(out, v)
	}
	for _, r := range raw {
		r = bytes.TrimSpace(r)
		var v bool
		if str, isStr := jsonString(r); isStr {
			v, ok = coerceBool(str)
		} else if string(r) == "true" {
			v, ok = true, true
		} else if string(r) == "false" {
			v, ok = false, true
		} else {
			ok = false
		}
		if !ok {
			return nil, false
		}
		out = append(out, v)
	}
	return out, true
}

// coerce turns the string into the canonical Go value of the type: string,
// int64, float64, bool, []string, []int64, []float64, []bool, or for json
// what encoding/json decodes into an any.
func coerce(typ, s string) (any, bool) {
	switch typ {
	case typeStr:
		return s, true
	case typeInt:
		return wrap(coerceInt(s))
	case typeFloat:
		return wrap(coerceFloat(s))
	case typeBool:
		return wrap(coerceBool(s))
	case typeListStr:
		return wrap(coerceListStr(s))
	case typeListInt:
		return wrap(coerceListInt(s))
	case typeListFloat:
		return wrap(coerceListFloat(s))
	case typeListBool:
		return wrap(coerceListBool(s))
	case typeJSON:
		var v any
		ok := coerceJSON(s, &v)
		return v, ok
	}
	return nil, false
}

func wrap[T any](v T, ok bool) (any, bool) { return v, ok }
