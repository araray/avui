import CAvui

/// Packed ABI version (`major << 16 | minor`) of the avui_c facade
/// (AVUI-ABI-009). Within a major every change is additive; a breaking change
/// ships as a new ABI major with a parallel symbol surface.
public struct ABIVersion: Equatable, CustomStringConvertible {
    public let major: UInt32
    public let minor: UInt32
    public let packed: UInt32

    public init(packed: UInt32) {
        self.packed = packed
        self.major = packed >> 16
        self.minor = packed & 0xFFFF
    }

    public init(major: UInt32, minor: UInt32) {
        self.major = major
        self.minor = minor
        self.packed = (major << 16) | minor
    }

    public var description: String { "\(major).\(minor) (packed \(packed))" }
}

/// Version probing against the loaded avui_c library (AVUI-ABI-014).
public enum AvuiABI {
    /// ABI version the Swift sources were compiled against, from the vendored
    /// canonical headers.
    public static var compiled: ABIVersion {
        ABIVersion(major: UInt32(AVUI_C_ABI_MAJOR), minor: UInt32(AVUI_C_ABI_MINOR))
    }

    /// Packed ABI version reported by the loaded library. Never fails;
    /// callable before any other entry point.
    public static var loaded: ABIVersion {
        ABIVersion(packed: avui_abi_version())
    }

    /// True when the loaded library's ABI major matches the compiled major.
    /// Additive minors are compatible by the ABI contract.
    public static var isCompatible: Bool { loaded.major == compiled.major }

    /// Throwing compatibility gate used by handle constructors.
    public static func requireCompatible() throws {
        guard isCompatible else {
            throw AvuiVersionError.incompatibleABI(loaded: loaded, compiled: compiled)
        }
    }
}

/// The loaded avui_c library speaks an ABI major this binding was not
/// compiled against.
public enum AvuiVersionError: Error, Equatable {
    case incompatibleABI(loaded: ABIVersion, compiled: ABIVersion)
}
