import CAvui

/// Decodes a length-bearing UTF-8 buffer into a String. Embedded NUL bytes
/// are preserved per the ABI string contract (AVUI-ABI-004); a NULL pointer
/// or zero length decodes as the empty string. Decoding never fails because
/// the callee guarantees valid UTF-8, but `decoding:as:` would substitute
/// replacement characters rather than trap if it ever were not.
func avuiString(_ ptr: UnsafePointer<CChar>?, _ len: Int) -> String {
    guard let ptr = ptr, len > 0 else { return "" }
    let bytes = UnsafeRawBufferPointer(start: ptr, count: len)
    return String(decoding: bytes, as: UTF8.self)
}

/// Passes a Swift string to the ABI as a pointer+length UTF-8 buffer,
/// borrowed for the duration of `body`. `withCString` is deliberately not
/// used: it would truncate at the first embedded NUL, while the ABI contract
/// preserves embedded NULs. An empty string is passed as NULL + 0, which the
/// contract defines as the empty string.
func withAvuiUTF8<R>(_ string: String, _ body: (UnsafePointer<CChar>?, Int) throws -> R) rethrows -> R {
    let bytes = [UInt8](string.utf8)
    return try bytes.withUnsafeBytes { raw in
        try body(raw.baseAddress?.assumingMemoryBound(to: CChar.self), raw.count)
    }
}
