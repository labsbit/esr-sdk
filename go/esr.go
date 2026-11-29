// Package esr loads typed settings from the local esr agent (env-plane).
//
//	type Settings struct {
//	    DatabaseURL string
//	    Debug       bool     `esr:",default=false"`
//	    Hosts       []string `esr:",default="`
//	    Token       string   `esr:"SERVICE_TOKEN"`
//	}
//
//	var s Settings
//	if err := esr.Load(&s, esr.Project("shop"), esr.Version("main")); err != nil {
//	    log.Fatal(err) // one *esr.SettingsError naming every problem and what to do
//	}
//
// Project and version are constants in the code; the environment never is: it
// is the agent's (development after `esr login`, or the deployment token's).
//
// For every field the value comes from the first source that has its
// variable: the process environment, the .env file, the agent, the default.
// The variable of a field is its name in upper snake case (DatabaseURL →
// DATABASE_URL) unless the tag names one.
//
// Struct tag: `esr:"[VARIABLE][,default=VALUE]"`; `esr:"-"` skips a field.
// For compatibility with the contract's short form, a tag without a comma
// that starts with "default=" is a default too. The default is everything
// behind "default=" and is coerced like a value from any other source.
//
// Field types: string, bool, int…int64, float32, float64, slices of those,
// pointers to those (optional: nil when no source has a value), and for JSON
// values any other type encoding/json can decode into (maps, structs, any,
// json.RawMessage). Embedded structs are flattened.
//
// The package has no dependencies, does no cryptography and never talks to
// the env-plane server. Behaviour: docs/contracts.md §8.
package esr

import (
	"encoding/json"
	"errors"
	"fmt"
	"reflect"
	"strings"
	"time"
)

// Option configures Load.
type Option func(*declaration)

// Project names the project (slug). Required.
func Project(slug string) Option { return func(d *declaration) { d.project = slug } }

// Version names the version of the project. Required.
func Version(name string) Option { return func(d *declaration) { d.version = name } }

// EnvFile names the .env file instead of ".env" in the working directory.
// The variable ESR_ENV_FILE still wins; an empty path means no file.
func EnvFile(path string) Option {
	return func(d *declaration) { d.envFile, d.hasEnvFile = path, true }
}

// ErrDeclaration is wrapped by the error Load returns when the declaration
// itself is wrong (a programming error): dst is not a pointer to a struct,
// project or version is missing, a field has an unsupported type or a default
// that does not fit its type.
var ErrDeclaration = errors.New("esr: invalid declaration")

// Load fills the struct dst points to. It loads once; values are not
// refreshed. On failure dst is untouched and the error is a *SettingsError
// (or wraps ErrDeclaration).
func Load(dst any, opts ...Option) error {
	return loadStruct(processRuntime(), dst, opts...)
}

func loadStruct(rt runtime, dst any, opts ...Option) error {
	var d declaration
	for _, o := range opts {
		o(&d)
	}
	if d.project == "" || d.version == "" {
		return fmt.Errorf("%w: esr.Project and esr.Version are required", ErrDeclaration)
	}
	ptr := reflect.ValueOf(dst)
	if ptr.Kind() != reflect.Pointer || ptr.IsNil() || ptr.Elem().Kind() != reflect.Struct {
		return fmt.Errorf("%w: Load needs a non-nil pointer to a struct", ErrDeclaration)
	}
	var targets [][]int // field index paths, parallel to d.fields
	if err := declare(ptr.Elem().Type(), nil, &d, &targets); err != nil {
		return err
	}
	values, err := rt.load(d)
	if err != nil {
		return err
	}
	for i, path := range targets {
		ptr.Elem().FieldByIndex(path).Set(values[i].(reflect.Value))
	}
	return nil
}

var (
	rawMessageType = reflect.TypeOf(json.RawMessage(nil))
	durationType   = reflect.TypeOf(time.Duration(0))
)

func declare(t reflect.Type, prefix []int, d *declaration, targets *[][]int) error {
	for i := 0; i < t.NumField(); i++ {
		sf := t.Field(i)
		tag, tagged := sf.Tag.Lookup("esr")
		if tag == "-" {
			continue
		}
		path := append(append([]int{}, prefix...), i)
		if sf.Anonymous && !tagged && sf.Type.Kind() == reflect.Struct {
			if err := declare(sf.Type, path, d, targets); err != nil {
				return err
			}
			continue
		}
		if !sf.IsExported() {
			continue
		}
		variable, def, hasDefault := parseTag(tag)
		if variable == "" {
			variable = variableName(sf.Name)
		}
		typ, decode := decoderFor(sf.Type)
		if decode == nil {
			return fmt.Errorf("%w: field %s.%s has unsupported type %s (use string, bool, int, float64, slices of "+
				"them, pointers to them, or a type encoding/json can decode)", ErrDeclaration, t.Name(), sf.Name, sf.Type)
		}
		f := fieldSpec{name: sf.Name, variable: variable, typ: typ, decode: decode}
		if hasDefault {
			v, ok := decode(def)
			if !ok {
				return fmt.Errorf("%w: the default of field %s.%s is not a valid %s", ErrDeclaration, t.Name(), sf.Name, typ)
			}
			f.hasDefault, f.def = true, v
		} else if sf.Type.Kind() == reflect.Pointer && typ != typeJSON {
			f.hasDefault, f.def = true, reflect.Zero(sf.Type) // optional: nil
		}
		d.fields = append(d.fields, f)
		*targets = append(*targets, path)
	}
	return nil
}

// parseTag reads `[VARIABLE][,default=VALUE]`; the default runs to the end
// of the tag, so it may contain commas.
func parseTag(tag string) (variable, def string, hasDefault bool) {
	if rest, ok := strings.CutPrefix(tag, "default="); ok {
		return "", rest, true
	}
	variable, rest, found := strings.Cut(tag, ",")
	if found {
		if v, ok := strings.CutPrefix(rest, "default="); ok {
			return variable, v, true
		}
	}
	return variable, "", false
}

// decoderFor returns the contract type of a Go type and a function turning a
// source string into a reflect.Value of exactly that Go type; nil if the type
// is not supported.
func decoderFor(t reflect.Type) (string, func(string) (any, bool)) {
	if t == durationType {
		return "", nil // an integer of nanoseconds would be a trap
	}
	if typ, set := scalar(t); set != nil {
		return typ, func(raw string) (any, bool) {
			v := reflect.New(t).Elem()
			return v, set(v, raw)
		}
	}
	switch t.Kind() {
	case reflect.Pointer:
		if typ, set := scalar(t.Elem()); set != nil && t.Elem() != durationType {
			return typ, func(raw string) (any, bool) {
				p := reflect.New(t.Elem())
				return p, set(p.Elem(), raw)
			}
		}
	case reflect.Slice:
		if t == rawMessageType {
			break
		}
		elem := t.Elem()
		if elem == durationType {
			return "", nil
		}
		switch {
		case elem.Kind() == reflect.String:
			return typeListStr, sliceDecoder(t, coerceListStr, func(v reflect.Value, x string) bool { v.SetString(x); return true })
		case elem.Kind() == reflect.Bool:
			return typeListBool, sliceDecoder(t, coerceListBool, func(v reflect.Value, x bool) bool { v.SetBool(x); return true })
		case isIntKind(elem.Kind()):
			return typeListInt, sliceDecoder(t, coerceListInt, setInt)
		case elem.Kind() == reflect.Float32 || elem.Kind() == reflect.Float64:
			return typeListFloat, sliceDecoder(t, coerceListFloat, setFloat)
		case elem.Kind() == reflect.Uint8:
			return "", nil // []byte: ambiguous
		}
	case reflect.Chan, reflect.Func, reflect.UnsafePointer, reflect.Uintptr, reflect.Complex64, reflect.Complex128,
		reflect.Uint, reflect.Uint8, reflect.Uint16, reflect.Uint32, reflect.Uint64:
		return "", nil
	}
	return typeJSON, func(raw string) (any, bool) {
		p := reflect.New(t)
		return p.Elem(), coerceJSON(raw, p.Interface())
	}
}

func isIntKind(k reflect.Kind) bool {
	switch k {
	case reflect.Int, reflect.Int8, reflect.Int16, reflect.Int32, reflect.Int64:
		return true
	}
	return false
}

func setInt(v reflect.Value, x int64) bool {
	if v.OverflowInt(x) {
		return false
	}
	v.SetInt(x)
	return true
}

func setFloat(v reflect.Value, x float64) bool {
	if v.OverflowFloat(x) {
		return false
	}
	v.SetFloat(x)
	return true
}

// scalar returns the contract type of a scalar Go type and a setter that
// coerces a source string into a value of it.
func scalar(t reflect.Type) (string, func(v reflect.Value, raw string) bool) {
	switch k := t.Kind(); {
	case k == reflect.String:
		return typeStr, func(v reflect.Value, raw string) bool { v.SetString(raw); return true }
	case k == reflect.Bool:
		return typeBool, func(v reflect.Value, raw string) bool {
			x, ok := coerceBool(raw)
			v.SetBool(x)
			return ok
		}
	case isIntKind(k):
		return typeInt, func(v reflect.Value, raw string) bool {
			x, ok := coerceInt(raw)
			return ok && setInt(v, x)
		}
	case k == reflect.Float32 || k == reflect.Float64:
		return typeFloat, func(v reflect.Value, raw string) bool {
			x, ok := coerceFloat(raw)
			return ok && setFloat(v, x)
		}
	}
	return "", nil
}

func sliceDecoder[T any](t reflect.Type, coerce func(string) ([]T, bool), set func(reflect.Value, T) bool) func(string) (any, bool) {
	return func(raw string) (any, bool) {
		xs, ok := coerce(raw)
		if !ok {
			return nil, false
		}
		out := reflect.MakeSlice(t, len(xs), len(xs))
		for i, x := range xs {
			if !set(out.Index(i), x) {
				return nil, false
			}
		}
		return out, true
	}
}
