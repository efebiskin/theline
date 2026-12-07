# PhoneCore

The phone's side of The Line's phone room (step 3 of the phone plan), without the app around it. It needs no
Xcode: `swift build` with the Command Line Tools is enough.

- `PairingPayload.parse`: the bare `LINEPHONE1-...` text and `theline://pair/LINEPHONE1-...`. Checks that the
  key gives the phone room it names, and allows plain http only with no pin to a loopback address.
- `PhoneKeys` and `Box`: HKDF-SHA256 (salt `the-line/phone/v1`) and AES-256-GCM boxes with phone_bridge.py's AAD
  (`the-line-phone|<out|in>|<room_id>|<event_id>|<sender>`).
- `Command`: `say` and `stop`, nothing else. `OutEvent`: `line` (with optional `human`, `via`, `re`), `state`,
  `removed`, `ack`; an unknown kind is `other`.
- `RelayClient`: relay.py's wire over URLSession, pinned to the first 16 bytes of the certificate's SHA-256. The
  check runs in the TLS handshake, before the request and its token are sent; a mismatch is sticky. Redirects are
  never followed, and answers over 16 MB are not read (read byte by byte: fine for lines; a chunked read would be
  faster near the cap).
- `NewestState`: shows the state event with the newest `ts`, never simply the last to arrive (a relay can hand an
  old sealed state out again).
- `Phone`: pair, pull, send. The caller must store the pulled lines and the new cursor before it pulls with the
  new `after`: the relay may drop boxes a device says it already holds. The phone key never leaves the phone, and the room key is never on it.

Test: `python3 tools/phone_core_test.py` (macOS) checks all of it against phone_bridge.py, a real phone_bridge.Bridge
and relay.py on 127.0.0.1, both plain and TLS with a fresh self-signed certificate.

Left for the app shell (needs Xcode and the owner's decisions): keep `PhoneState` in the Keychain, the camera QR reader
and the `theline://` URL scheme, App Transport Security settings for a self-signed relay, the UI, and push alerts.
