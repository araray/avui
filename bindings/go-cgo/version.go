package avui

import "fmt"

// ABIVersion reports the packed ABI version of the loaded library as
// (major, minor). It never fails and is callable before any other entry
// point.
func ABIVersion() (major, minor uint32) {
	v := cABIVersion()
	return v >> 16, v & 0xffff
}

// CompiledABIVersion reports the ABI version of the C headers this package
// was compiled against.
func CompiledABIVersion() (major, minor uint32) {
	return cCompiledABIMajor, cCompiledABIMinor
}

// CheckABI verifies the loaded library can serve this binding: same ABI
// major, and a library minor at least as new as the compiled headers
// (within a major every change is additive).
func CheckABI() error {
	libMajor, libMinor := ABIVersion()
	hdrMajor, hdrMinor := CompiledABIVersion()
	if libMajor != hdrMajor {
		return fmt.Errorf("avui: ABI major mismatch: binding built for %d.x, library is %d.%d",
			hdrMajor, libMajor, libMinor)
	}
	if libMinor < hdrMinor {
		return fmt.Errorf("avui: ABI minor too old: binding built for %d.%d, library is %d.%d",
			hdrMajor, hdrMinor, libMajor, libMinor)
	}
	return nil
}
