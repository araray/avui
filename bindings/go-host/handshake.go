package host

import (
	"fmt"
	"strconv"
	"strings"
)

// HELLO/WELCOME version and capability negotiation (Schema 4.1, host mode):
// byte-compatible with ipc_hello_to_json / ipc_welcome_from_json and the
// client-side acceptance rules of the H1 reference implementation.

// ProtocolVersion is the framed-envelope protocol version.
type ProtocolVersion struct {
	Major uint16
	Minor uint16
}

// HostProtocolVersion is the version the host mode speaks (protocol.hpp:
// kHostProtocolVersion).
var HostProtocolVersion = ProtocolVersion{1, 0}

func (v ProtocolVersion) String() string {
	return strconv.Itoa(int(v.Major)) + "." + strconv.Itoa(int(v.Minor))
}

// ParseProtocolVersion parses the "major.minor" spelling, like
// ipc_protocol_version_from_string.
func ParseProtocolVersion(text string) (ProtocolVersion, bool) {
	dot := strings.IndexByte(text, '.')
	if dot <= 0 || dot+1 == len(text) || strings.IndexByte(text[dot+1:], '.') >= 0 {
		return ProtocolVersion{}, false
	}
	major, err := strconv.ParseUint(text[:dot], 10, 16)
	if err != nil {
		return ProtocolVersion{}, false
	}
	minor, err := strconv.ParseUint(text[dot+1:], 10, 16)
	if err != nil {
		return ProtocolVersion{}, false
	}
	return ProtocolVersion{uint16(major), uint16(minor)}, true
}

// Peer roles (to_string(IpcPeerRole)); the host mode requires HostClient.
const (
	RoleViewWorker     = "view-worker"
	RoleProviderWorker = "provider-worker"
	RoleHostClient     = "host-client"
)

// Hello is the avui.ipc.hello/v1 payload.
type Hello struct {
	Role         string
	PeerID       string
	PID          int64
	Protocol     ProtocolVersion
	Capabilities []string
}

const (
	maxTokenBytes      = 256
	maxCapabilityBytes = 128
	maxCapabilities    = 256
)

func validToken(value string, maxBytes int) bool {
	return value != "" && len(value) <= maxBytes && !strings.ContainsRune(value, 0)
}

func validateCapabilities(capabilities []string) error {
	if len(capabilities) > maxCapabilities {
		return fmt.Errorf("IPC capability list exceeds 256 entries")
	}
	seen := make(map[string]bool, len(capabilities))
	for _, capability := range capabilities {
		if !validToken(capability, maxCapabilityBytes) || seen[capability] {
			return fmt.Errorf("IPC capabilities must be unique non-empty bounded strings")
		}
		seen[capability] = true
	}
	return nil
}

// EncodeHello validates and serializes the HELLO payload, byte-identical to
// ipc_hello_to_json.
func EncodeHello(hello Hello) ([]byte, error) {
	if !validToken(hello.PeerID, maxTokenBytes) || hello.PID <= 0 ||
		(hello.Role != RoleViewWorker && hello.Role != RoleProviderWorker &&
			hello.Role != RoleHostClient) {
		return nil, fmt.Errorf("IPC HELLO identity or pid is invalid")
	}
	if err := validateCapabilities(hello.Capabilities); err != nil {
		return nil, err
	}
	capabilities := make([]any, len(hello.Capabilities))
	for i, capability := range hello.Capabilities {
		capabilities[i] = capability
	}
	return EncodeIPCJSON(map[string]any{
		"$schema":      "avui.ipc.hello/v1",
		"role":         hello.Role,
		"peer_id":      hello.PeerID,
		"pid":          hello.PID,
		"protocol":     hello.Protocol.String(),
		"capabilities": capabilities,
	}, DefaultMaxFrame-2)
}

// Welcome is the negotiated avui.ipc.welcome/v1 payload.
type Welcome struct {
	Protocol     ProtocolVersion
	Codec        string // "messagepack" | "cbor" | "json"
	Compression  bool
	RunID        string
	ViewSpec     map[string]any
	ConfigSubset map[string]any
	ThemeDigest  string
	Capabilities []string
}

var welcomeKeys = map[string]bool{
	"$schema": true, "protocol": true, "codec": true, "compression": true,
	"run_id": true, "view_spec": true, "config_subset": true,
	"theme_digest": true, "capabilities": true,
}

// EncodeWelcome serializes a WELCOME payload (test tooling and loopback
// servers; host-mode clients normally only decode), byte-identical to
// ipc_welcome_to_json.
func EncodeWelcome(welcome Welcome) ([]byte, error) {
	if !validToken(welcome.RunID, maxTokenBytes) || !validToken(welcome.ThemeDigest, 512) ||
		(welcome.Codec != "messagepack" && welcome.Codec != "cbor" && welcome.Codec != "json") {
		return nil, fmt.Errorf("IPC WELCOME identity fields are invalid")
	}
	if welcome.ViewSpec == nil {
		welcome.ViewSpec = map[string]any{}
	}
	if welcome.ConfigSubset == nil {
		welcome.ConfigSubset = map[string]any{}
	}
	if err := checkJSONBounds(welcome.ViewSpec, MaxJSONDepth, MaxJSONNodes); err != nil {
		return nil, fmt.Errorf("IPC view_spec must be exact bounded JSON")
	}
	if err := checkJSONBounds(welcome.ConfigSubset, MaxJSONDepth, MaxJSONNodes); err != nil {
		return nil, fmt.Errorf("IPC config_subset must be exact bounded JSON")
	}
	if err := validateCapabilities(welcome.Capabilities); err != nil {
		return nil, err
	}
	capabilities := make([]any, len(welcome.Capabilities))
	for i, capability := range welcome.Capabilities {
		capabilities[i] = capability
	}
	return EncodeIPCJSON(map[string]any{
		"$schema":       "avui.ipc.welcome/v1",
		"protocol":      welcome.Protocol.String(),
		"codec":         welcome.Codec,
		"compression":   welcome.Compression,
		"run_id":        welcome.RunID,
		"view_spec":     welcome.ViewSpec,
		"config_subset": welcome.ConfigSubset,
		"theme_digest":  welcome.ThemeDigest,
		"capabilities":  capabilities,
	}, DefaultMaxFrame-2)
}

// DecodeWelcome parses and strictly validates a WELCOME payload, like
// ipc_welcome_from_json (exact key set included).
func DecodeWelcome(payload []byte) (Welcome, error) {
	document, err := DecodeIPCJSON(payload)
	if err != nil {
		return Welcome{}, err
	}
	if len(document) != len(welcomeKeys) {
		return Welcome{}, fmt.Errorf("IPC handshake payload shape is invalid")
	}
	for key := range document {
		if !welcomeKeys[key] {
			return Welcome{}, fmt.Errorf("IPC handshake payload has unknown fields")
		}
	}
	if document["$schema"] != "avui.ipc.welcome/v1" {
		return Welcome{}, fmt.Errorf("IPC WELCOME field types are invalid")
	}
	var welcome Welcome
	protocol, ok := document["protocol"].(string)
	codec, codecOK := document["codec"].(string)
	compression, compressionOK := document["compression"].(bool)
	runID, runOK := document["run_id"].(string)
	digest, digestOK := document["theme_digest"].(string)
	if !ok || !codecOK || !compressionOK || !runOK || !digestOK {
		return Welcome{}, fmt.Errorf("IPC WELCOME field types are invalid")
	}
	parsed, valid := ParseProtocolVersion(protocol)
	if !valid {
		return Welcome{}, fmt.Errorf("IPC WELCOME protocol or codec is invalid")
	}
	if codec != "messagepack" && codec != "cbor" && codec != "json" {
		return Welcome{}, fmt.Errorf("IPC WELCOME protocol or codec is invalid")
	}
	welcome.Protocol = parsed
	welcome.Codec = codec
	welcome.Compression = compression
	welcome.RunID = runID
	welcome.ThemeDigest = digest
	welcome.ViewSpec, _ = document["view_spec"].(map[string]any)
	welcome.ConfigSubset, _ = document["config_subset"].(map[string]any)
	if welcome.ViewSpec == nil || welcome.ConfigSubset == nil {
		return Welcome{}, fmt.Errorf("IPC WELCOME field types are invalid")
	}
	capabilities, err := parseCapabilities(document["capabilities"])
	if err != nil {
		return Welcome{}, err
	}
	welcome.Capabilities = capabilities
	// Round-trip revalidation mirrors ipc_welcome_from_json, which runs the
	// value back through ipc_welcome_to_json.
	if _, err := EncodeWelcome(welcome); err != nil {
		return Welcome{}, err
	}
	return welcome, nil
}

func parseCapabilities(value any) ([]string, error) {
	list, ok := value.([]any)
	if !ok {
		return nil, fmt.Errorf("IPC capabilities must be an array")
	}
	capabilities := make([]string, 0, len(list))
	for _, item := range list {
		text, ok := item.(string)
		if !ok {
			return nil, fmt.Errorf("IPC capability must be a string")
		}
		capabilities = append(capabilities, text)
	}
	if err := validateCapabilities(capabilities); err != nil {
		return nil, err
	}
	return capabilities, nil
}
