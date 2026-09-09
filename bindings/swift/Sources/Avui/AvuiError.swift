import CAvui

/// Structured error projected from the Schema 12.1 `avui_error_t`
/// (AVUI-ABI-007/008). Every fallible wrapper call throws this on any non-OK
/// status; a bare status integer is never the only error channel.
public struct AvuiError: Error, Equatable, CustomStringConvertible {
    /// Which `avui_status` produced the failure.
    public enum Status: Int32 {
        case error = 1
        case invalidArgument = 2
        case fatal = 3
    }

    /// Closed category set of Schema 12.1 (ordinals match
    /// `avui_error_category` / `avui::ErrorCategory`).
    public enum Category: Int32 {
        case runtime = 0
        case config = 1
        case `protocol` = 2
        case io = 3
        case capability = 4
    }

    /// One entry of the sanitized cause chain (outermost first, matching the
    /// avui.error/v1 causeChain order).
    public struct Cause: Equatable {
        public var type: String
        public var message: String
    }

    public let status: Status
    /// Stable string-mapped numeric code (FNV-1a of `codeString`).
    public let code: Int32
    /// Authoritative dotted code text, e.g. "abi.invalid_utf8".
    public let codeString: String
    public let category: Category
    /// True when the failure is retryable after correction.
    public let isRetryable: Bool
    /// True when the failure is fatal-classified: afterwards only
    /// destroy/release entry points remain meaningful for the involved
    /// handles.
    public let isFatal: Bool
    public let message: String
    /// Optional JSON object with structured context.
    public let contextJSON: String?
    public let causes: [Cause]

    /// Snapshots a callee-owned projection. Borrowed strings are decoded
    /// immediately: the primaries before any further fallible call, and each
    /// cause right after the `avui_error_cause` call that yields it, staying
    /// within the ABI lifetime rule ("valid until the next fallible avui_c
    /// call on the same thread").
    init(status: avui_status, projection: avui_error_t) {
        var p = projection
        self.status = Status(rawValue: Int32(status.rawValue)) ?? .error
        self.code = p.code
        self.codeString = avuiString(p.code_string, p.code_string_len)
        self.category = Category(rawValue: p.category) ?? .runtime
        self.isRetryable = p.retryable != 0
        self.isFatal = p.fatal != 0
        self.message = avuiString(p.message, p.message_len)
        self.contextJSON = p.context_json.map { avuiString($0, p.context_json_len) }

        var chain: [Cause] = []
        let count = avui_error_cause_count(&p)
        chain.reserveCapacity(Int(count))
        for index in 0..<count {
            var cause = avui_error_cause_t()
            cause.size = UInt32(MemoryLayout<avui_error_cause_t>.size)
            guard avui_error_cause(&p, index, &cause).rawValue == AVUI_STATUS_OK.rawValue else {
                break
            }
            chain.append(Cause(type: avuiString(cause.type, cause.type_len),
                               message: avuiString(cause.message, cause.message_len)))
        }
        self.causes = chain
    }

    public var description: String {
        "AvuiError(\(codeString.isEmpty ? "code \(code)" : codeString), \(category): \(message))"
    }
}

/// Throws the `AvuiError` projection of `err` when `status` is not OK.
func avuiCheck(_ status: avui_status, _ err: avui_error_t) throws {
    guard status.rawValue == AVUI_STATUS_OK.rawValue else {
        throw AvuiError(status: status, projection: err)
    }
}

/// A size-initialized Schema 12.1 error projection (the C `AVUI_ERROR_INIT`
/// macro is not importable, so the `size` gate is set explicitly).
func avuiFreshError() -> avui_error_t {
    var err = avui_error_t()
    err.size = UInt32(MemoryLayout<avui_error_t>.size)
    return err
}
