// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "Transcribo",
    platforms: [.macOS(.v14)],
    products: [.executable(name: "Transcribo", targets: ["Transcribo"])],
    dependencies: [
        .package(url: "https://github.com/FluidInference/FluidAudio.git", exact: "0.18.5", traits: ["Diarizer"]),
        .package(url: "https://github.com/sparkle-project/Sparkle.git", exact: "2.10.1"),
    ],
    targets: [
        .executableTarget(
            name: "Transcribo",
            dependencies: [
                .product(name: "FluidAudio", package: "FluidAudio"),
                .product(name: "Sparkle", package: "Sparkle"),
            ],
            path: ".",
            exclude: [
                "Info.plist", "Resources", "Transcribo.entitlements", "backend.spec", "build-dmg.sh",
                "build-ffmpeg.sh", "collect-licenses.py", "desktop_server.py", "requirements.txt",
                "smoke-test.py", "verify-bundle.py", "generate-appcast.sh",
            ],
            linkerSettings: [
                .unsafeFlags(["-Xlinker", "-rpath", "-Xlinker", "@executable_path/../Frameworks"]),
            ]
        ),
    ],
    swiftLanguageModes: [.v5]
)
