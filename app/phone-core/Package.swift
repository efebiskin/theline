// swift-tools-version:5.9
// The Line's phone core (step 3 of the phone plan, the part that needs no Xcode): the pairing payload, the phone
// room's sealed boxes, the two commands, and a relay client pinned to the relay's certificate. Standard library,
// Foundation, CryptoKit and Security only. The iPhone app (later, with Xcode) is a thin shell over this.
import PackageDescription

let package = Package(
    name: "PhoneCore",
    platforms: [.macOS(.v13), .iOS(.v16)],
    products: [.library(name: "PhoneCore", targets: ["PhoneCore"])],
    targets: [
        .target(name: "PhoneCore"),
        // Used by tools/phone_core_test.py to check this package against phone_bridge.py and a real relay.
        .executableTarget(name: "phonecore-check", dependencies: ["PhoneCore"]),
    ]
)
