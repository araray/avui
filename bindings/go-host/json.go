package host

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"
	"unicode/utf8"
)

// Canonical JSON: byte-for-byte compatible with nlohmann::json::dump() as
// used by the reference implementation — object keys sorted byte-wise,
// compact separators, minimal string escaping (only '"', '\\' and control
// characters), UTF-8 passed through unescaped, integers in plain decimal.
// This is the codec every framed payload family on the host channel uses.

// MarshalJSON canonicalizes a JSON value (nil, bool, string, json.Number,
// int/int64/uint64, float64, []any, map[string]any) exactly like the C++
// reference encoder.
func MarshalJSON(value any) ([]byte, error) {
	var buf bytes.Buffer
	if err := marshalValue(&buf, value); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

func marshalValue(buf *bytes.Buffer, value any) error {
	switch v := value.(type) {
	case nil:
		buf.WriteString("null")
	case bool:
		if v {
			buf.WriteString("true")
		} else {
			buf.WriteString("false")
		}
	case string:
		marshalString(buf, v)
	case json.Number:
		if !json.Valid([]byte(v)) {
			return fmt.Errorf("invalid JSON number %q", string(v))
		}
		buf.WriteString(string(v))
	case int:
		buf.WriteString(strconv.FormatInt(int64(v), 10))
	case int64:
		buf.WriteString(strconv.FormatInt(v, 10))
	case uint64:
		buf.WriteString(strconv.FormatUint(v, 10))
	case float64:
		if math.IsInf(v, 0) || math.IsNaN(v) {
			return fmt.Errorf("JSON number must be finite")
		}
		text := strconv.FormatFloat(v, 'g', -1, 64)
		if !strings.ContainsAny(text, ".eEnN") {
			// nlohmann dumps integral doubles with a trailing ".0".
			text += ".0"
		}
		buf.WriteString(text)
	case []any:
		buf.WriteByte('[')
		for i, item := range v {
			if i > 0 {
				buf.WriteByte(',')
			}
			if err := marshalValue(buf, item); err != nil {
				return err
			}
		}
		buf.WriteByte(']')
	case map[string]any:
		keys := make([]string, 0, len(v))
		for key := range v {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		buf.WriteByte('{')
		for i, key := range keys {
			if i > 0 {
				buf.WriteByte(',')
			}
			marshalString(buf, key)
			buf.WriteByte(':')
			if err := marshalValue(buf, v[key]); err != nil {
				return err
			}
		}
		buf.WriteByte('}')
	default:
		return fmt.Errorf("unsupported JSON value of type %T", value)
	}
	return nil
}

func marshalString(buf *bytes.Buffer, s string) {
	buf.WriteByte('"')
	for i := 0; i < len(s); i++ {
		c := s[i]
		switch c {
		case '"':
			buf.WriteString(`\"`)
		case '\\':
			buf.WriteString(`\\`)
		case '\b':
			buf.WriteString(`\b`)
		case '\t':
			buf.WriteString(`\t`)
		case '\n':
			buf.WriteString(`\n`)
		case '\f':
			buf.WriteString(`\f`)
		case '\r':
			buf.WriteString(`\r`)
		default:
			if c < 0x20 {
				fmt.Fprintf(buf, `\u%04x`, c)
			} else {
				buf.WriteByte(c)
			}
		}
	}
	buf.WriteByte('"')
}

// Structural decode bounds, matching the reference (max depth 64, max
// 100000 nodes).
const (
	MaxJSONDepth = 64
	MaxJSONNodes = 100000
)

// ParseJSON decodes one JSON document with the reference implementation's
// strictness: valid UTF-8 required, duplicate object keys rejected, depth
// and node counts bounded. Numbers decode as json.Number so integer
// precision is never lost.
func ParseJSON(data []byte) (any, error) {
	return ParseJSONBounded(data, MaxJSONDepth, MaxJSONNodes)
}

// ParseJSONBounded is ParseJSON with explicit structural bounds.
func ParseJSONBounded(data []byte, maxDepth, maxNodes int) (any, error) {
	if maxDepth <= 0 || maxNodes <= 0 {
		return nil, fmt.Errorf("JSON structural bounds must be positive")
	}
	if !utf8.Valid(data) {
		return nil, fmt.Errorf("JSON document is not valid UTF-8")
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	depth := 0
	nodes := 0
	value, err := parseValue(decoder, &depth, &nodes, maxDepth, maxNodes)
	if err != nil {
		return nil, err
	}
	if decoder.More() {
		return nil, fmt.Errorf("trailing data after JSON document")
	}
	return value, nil
}

func parseValue(decoder *json.Decoder, depth, nodes *int, maxDepth, maxNodes int) (any, error) {
	token, err := decoder.Token()
	if err != nil {
		return nil, fmt.Errorf("JSON document is malformed: %w", err)
	}
	*nodes++
	if *nodes > maxNodes {
		return nil, fmt.Errorf("JSON document exceeds the node bound")
	}
	switch t := token.(type) {
	case json.Delim:
		if t == '{' {
			*depth++
			if *depth > maxDepth {
				return nil, fmt.Errorf("JSON document exceeds the depth bound")
			}
			object := make(map[string]any)
			for decoder.More() {
				keyToken, err := decoder.Token()
				if err != nil {
					return nil, fmt.Errorf("JSON document is malformed: %w", err)
				}
				key, ok := keyToken.(string)
				if !ok {
					return nil, fmt.Errorf("JSON object key must be a string")
				}
				if _, exists := object[key]; exists {
					return nil, fmt.Errorf("JSON document contains a duplicate object key")
				}
				item, err := parseValue(decoder, depth, nodes, maxDepth, maxNodes)
				if err != nil {
					return nil, err
				}
				object[key] = item
			}
			if _, err := decoder.Token(); err != nil { // closing delim
				return nil, fmt.Errorf("JSON document is malformed: %w", err)
			}
			*depth--
			return object, nil
		}
		if t == '[' {
			*depth++
			if *depth > maxDepth {
				return nil, fmt.Errorf("JSON document exceeds the depth bound")
			}
			array := []any{}
			for decoder.More() {
				item, err := parseValue(decoder, depth, nodes, maxDepth, maxNodes)
				if err != nil {
					return nil, err
				}
				array = append(array, item)
			}
			if _, err := decoder.Token(); err != nil {
				return nil, fmt.Errorf("JSON document is malformed: %w", err)
			}
			*depth--
			return array, nil
		}
		return nil, fmt.Errorf("JSON document is malformed: unexpected delimiter")
	default:
		return t, nil
	}
}

// --- bounded field helpers (the require_* projections of the reference) ---

func requireObject(value any, what string) (map[string]any, error) {
	object, ok := value.(map[string]any)
	if !ok {
		return nil, fmt.Errorf("%s must be a JSON object", what)
	}
	return object, nil
}

func requireStringField(object map[string]any, key string, maxBytes int) (string, error) {
	value, ok := object[key]
	if !ok {
		return "", fmt.Errorf("field %q is missing", key)
	}
	text, ok := value.(string)
	if !ok || text == "" || len(text) > maxBytes {
		return "", fmt.Errorf("field %q is missing or out of domain", key)
	}
	return text, nil
}

func requireUintField(object map[string]any, key string) (uint64, error) {
	value, ok := object[key]
	if !ok {
		return 0, fmt.Errorf("field %q is missing", key)
	}
	number, ok := value.(json.Number)
	if !ok {
		return 0, fmt.Errorf("field %q must be an unsigned integer", key)
	}
	parsed, err := strconv.ParseUint(number.String(), 10, 64)
	if err != nil {
		return 0, fmt.Errorf("field %q must be an unsigned integer", key)
	}
	return parsed, nil
}

func requireIntField(object map[string]any, key string) (int64, error) {
	value, ok := object[key]
	if !ok {
		return 0, fmt.Errorf("field %q is missing", key)
	}
	number, ok := value.(json.Number)
	if !ok {
		return 0, fmt.Errorf("field %q must be an integer", key)
	}
	parsed, err := strconv.ParseInt(number.String(), 10, 64)
	if err != nil {
		return 0, fmt.Errorf("field %q must be an integer", key)
	}
	return parsed, nil
}
