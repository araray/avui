// swift-tools-version: 5.7
//
// SwiftPM package for the AVUI Swift binding (AVUI-ABI-014), layered over the
// canonical avui_c C ABI (cpp/include/avui/c/*.h, manifest
// cpp/abi/avui_c_abi.json).
//
// The C target `CAvui` vendors the canonical public headers under
// Sources/CAvui/include (kept in sync by scripts/sync-c-headers.sh; SwiftPM
// requires all target headers to live inside the package directory) and links
// the installed `avui_c` library. Point the build at the library location
// with the standard SwiftPM overrides, e.g.:
//
//   swift build -Xlinker -L/path/to/avui/lib
//   swift test  -Xlinker -L/path/to/avui/lib
//
// At runtime the loader must find libavui_c (LD_LIBRARY_PATH /
// DYLD_LIBRARY_PATH / install rpath).
import PackageDescription

let package = Package(
    name: "Avui",
    products: [
        .library(name: "Avui", targets: ["Avui"]),
        .executable(name: "avui-headless", targets: ["avui-headless"]),
    ],
    targets: [
        .target(
            name: "CAvui",
            path: "Sources/CAvui",
            publicHeadersPath: "include",
            linkerSettings: [
                .linkedLibrary("avui_c"),
            ]
        ),
        .target(
            name: "Avui",
            dependencies: ["CAvui"],
            path: "Sources/Avui"
        ),
        .executableTarget(
            name: "avui-headless",
            dependencies: ["Avui"],
            path: "Sources/avui-headless"
        ),
        .testTarget(
            name: "AvuiTests",
            dependencies: ["Avui", "CAvui"],
            path: "Tests/AvuiTests"
        ),
    ]
)
