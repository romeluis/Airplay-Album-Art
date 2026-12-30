# AirPlay Album Art Display — System Design

Show the album art of whatever is currently AirPlaying to the HomePods and HomeViews on a 64x64
RGB LED matrix, with a thin white progress bar along the bottom. When nothing is
playing (or the server is unreachable), the display is solid black.

## Hardware

| Stage | Display | Controller |
|---|---|---|
| Preview | Adafruit ESP32-S3 Reverse TFT Feather — 240x135 ST7789 TFT | same board |
| Matrix | 64x64 P3 HUB75 RGB LED matrix (192x192mm, 1/32 scan, 5V, SMD2121) | Adafruit ESP32-S3 Reverse TFT Feather, built-in TFT unused |

The interim TFT shows a **letterboxed preview** of the exact same 64x64 frame the
matrix would receive (see [Rendering](#rendering)). Swapping to the real matrix
changes only the output driver, never the rendering.

## Why a Mac mini service?

Music is AirPlayed to the HomePods from *any* device (iPhone, iPad, Mac). The Mac
mini's own now-playing APIs only see local playback, so they are useless here.
Instead, a Python service on the always-on Mac mini uses
[pyatv](https://pyatv.dev) to connect to each HomePod directly over the LAN and
receive **push updates** for playback state and artwork — source-agnostic: it sees
whatever the HomePod itself is playing.

## Architecture

```
iPhone / iPad / Mac ──AirPlay──▶  HomePods (multiple rooms)
                                      │
                                      │  pyatv push listeners
                                      │  (playback state + artwork)
                                      ▼
                        Mac mini — Python service (launchd)
                          • monitors all speakers
                          • arbitrates the "active" source
                          • art → 64x64 RGB565
                          • WebSocket server (push)
                                      │
                                      │  WebSocket over LAN
                                      ▼
                        ESP32-S3 firmware
                          • 64x64 RGB565 canvas (single source of truth)
                          • interpolates progress locally between updates
                          • output driver: TFT preview now, HUB75 later
```

---

## Python service (`service/`)

Python 3.11+, managed with **uv**. Dependencies: `pyatv`, `Pillow`, `websockets`,
`PyYAML`. Fully asyncio (pyatv is asyncio-native).

### Discovery & monitoring

- Speakers are HomePods (`AudioAccessory*`) and HomeViews (`HomeAccessory*`),
  found with pyatv's zeroconf scan every 60 s.
- `discovery.auto: true` (default) monitors every speaker found; devices can
  also be listed in `config.yaml`.
- One pyatv connection + `PushListener` per speaker. The listener fires on every
  playback change (play/pause/track change/seek).
- A device is known by all its AirPlay/RAOP identifiers, compared without
  punctuation: AirPlay says `AA:BB:CC:DD:EE:FF`, RAOP `AABBCCDDEEFF`.
- Connections are supervised: on drop, reconnect with exponential backoff (max
  ~30s). A speaker being offline is normal, and logged once per outage.

### Pairing HomeViews

HomePods report now-playing to anyone when speaker access is "Everyone" (Home
app > Home Settings > Speakers & TV). A HomeView also needs one-time pairing
with a PIN shown on its screen:

```
cd service && uv run airplay-art pair
```

Credentials are stored in `~/.config/airplay-art/pyatv.json` (mode 0600), and the
running service picks them up within a minute. Two workarounds for pyatv 0.18.0,
which predates the HomeView: pairing adds the `X-Apple-Client-Name` header,
without which no PIN is displayed (postlund/pyatv#2894), and the connection uses
`MrpTunnel.Force`, because pyatv doesn't know HomeViews report now-playing
(postlund/pyatv#2952).

### Arbitration (multiple speakers)

- **Playing** = device state `Playing` or `Seeking`, media type Music, and an
  artist or album field present. Speakers often double as TV speakers; shows and
  movies never take over the display, including those labelled Music, which have
  neither field. (Untagged web audio sends *empty* fields, and does count.)
- **Active source** = the speaker that most recently started playing. If it
  stops, fall back to any other still playing. If none, the system is **idle**:
  clients are told "nothing playing" → black screen.
- **Groups:** both halves of a stereo pair (shared `tsid`) and all members of an
  AirPlay group (shared `gid`) report the same playback. The active source
  doesn't move to another member that started with it, or to any speaker playing
  the same track, but any member can take over if it drops.
- **Gaps:** `Idle`, `Loading` or empty metadata between tracks is ridden out for
  3 s. A pause blanks the display at once.

### Mixing (Automix)

While Apple Music blends two tracks it changes the playback rate, which pyatv
reports as `Seeking`, typically for 7-19 s, still describing the outgoing track.
The incoming one appears when the blend ends, already part-way through.

- A rate change after normal playback of the same track, lasting 0.4 s, sets
  `mixing` in the state frame. It ends with the track change, normal speed, or
  after 25 s (so sped-up podcasts don't count as an endless mix).
- The service asks the device for the next queue item, and if that works sends
  the incoming cover right away with a long fade. If the mix is abandoned, the
  current cover is sent again.

### Artwork pipeline

Artwork resolution chain (AirPlay streams from phone apps often don't embed
artwork in their metadata, and the first push updates after a stream starts can
have empty metadata — art resolution waits for metadata and falls back):

1. **Disk cache** — processed art (~8 KB/album) keyed by artist+album, stored
   in `~/Library/Caches/airplay-art` with LRU eviction, capped at 1 GiB by
   default (configurable via `cache:` in config.yaml). A hit skips everything
   below — replayed tracks resolve instantly.
2. **Native** — `atv.metadata.artwork()`, retried 4x @ 1.5s (artwork often lags
   the track-change push by a moment). After 1 s the online lookups below start
   alongside it, and the first result wins.
3. **iTunes Lookup API** by the track's iTunes Store identifier, when present
   (exact match).
4. **Deezer search API** — field-scoped `artist:"…" track:"…"` queries with
   precise ranking; album search as a second pass.
5. **iTunes Search API** — fuzzy, last resort.
6. **Music-note placeholder** — gray beamed eighth notes on black, generated
   server-side so it renders identically on every display.

Artwork belongs to the track, not the speaker: a change of source never restarts
a fetch. Each online provider is independent, so one being unreachable only means
the next is tried. After showing the placeholder the chain is retried 10 s and
30 s later.

Successful native/lookup resolutions are written back to the cache; the
placeholder is never cached (a later replay retries the full chain).

All APIs are keyless. Every non-exact result is validated against the track's
artist AND title/album (DJ-mix segments etc. carry the artist's name with
unrelated cover art) — no confident match means the placeholder, never a wrong
cover.

Processing of whichever raw image wins:

1. Raw artwork bytes (usually JPEG/PNG, any size).
2. Pillow: center-crop to square → **Lanczos** downscale to **64x64** → RGB.
3. Convert to **RGB565 big-endian**, row-major, top-left origin: 64·64·2 =
   **8,192 bytes**.
4. `art_id` = first 8 bytes of SHA-256 of the raw artwork bytes, hex-encoded
   (16 chars). Used for dedup/reference.
5. `separator` flag = `true` when the mean luminance (ITU-R BT.601) of the bottom
   4 rows of the 64x64 image is ≥ 160/255 — i.e. the art is light where the white
   progress bar sits, so the firmware should draw a black divider row.
6. No artwork available (some sources) → art payload of all-black pixels with
   `art_id = "0000000000000000"`.

### WebSocket protocol

Server listens on `ws://<mac-mini>:8765/` (port configurable). Server → client
only; clients never send application messages (pings are protocol-level).

**Text frame — `state` (JSON):**

```json
{
  "type": "state",
  "playing": true,
  "position": 83.4,          // seconds, at time `ts`
  "duration": 214.0,         // seconds; 0 or null → hide progress bar
  "ts": 1730000000.123,      // server epoch seconds when position was sampled
  "art_pending": false,      // an artwork fetch is in flight (see below)
  "art_id": "a1b2c3d4e5f60718",
  "separator": false,
  "mixing": false,           // Automix is blending into the next track
  "fade_ms": 600             // crossfade length for the next art frame
}
```

`art_pending` is true while artwork is being resolved and there is nothing better
to show: from the start when coming from idle, otherwise after 2.5 s, during
which the previous cover stays up. Clients show a loading animation while it is
set.

`fade_ms` is 600 for an ordinary track change, 8000 for the incoming cover during
a mix, and 2000 for a cover that arrives as a mix ends. It is always sent before
the art frame it applies to. Clients that don't know `mixing` and `fade_ms` can
ignore them.

Sent: on every playback change, and every **5 s** as resync/keepalive while
playing. When idle: `{"type":"state","playing":false}` once, then keepalives.

**Binary frame — `art`:**

```
bytes 0..15   art_id (16 ASCII hex chars, matches state.art_id)
bytes 16..8207  8,192 bytes RGB565 big-endian, row-major, 64x64
```

Sent when the artwork changes, and **immediately on client connect** together
with a `state` frame (full snapshot — this is what makes ESP32 reconnection
seamless).

Client rule: while `art_pending` is true, show the loading animation; when it
goes false the currently-held art is correct (a binary frame is only sent when
the artwork actually changed, so don't wait for one).

### Service management

On the Mac mini the service is currently run by the **Home Server** app, which
starts it, restarts it and keeps its log in `~/.homeserver/logs/airplay-art.log`.
It checks every 10 s that the port accepts connections; the service leaves those
checks out of its log. The LaunchAgent below is the standalone alternative and is
disabled there; don't enable both, as they'd compete for the port.

The service must survive Mac mini reboots and crashes. It runs as a **LaunchAgent**
with `RunAtLoad` + `KeepAlive`; launchd restarts it on crash and starts it at
login/boot. Template: `service/launchd/com.romeluis.airplay-art.plist` (invokes
`uv run airplay-art` with the project directory as working dir).

Install:

```
cp service/launchd/com.romeluis.airplay-art.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.romeluis.airplay-art.plist
```

Logs go to `~/Library/Logs/airplay-art.log` (path set in the plist).

---

## ESP32 firmware (`firmware/`)

PlatformIO, Arduino framework. Build environments:

- `tft-preview`: Adafruit ESP32-S3 Reverse TFT Feather preview.
- `hub75-p3`: same Feather driving the P3 HUB75 matrix.
- `hub75-p3-s3-devkit`: ESP32-S3 dev board driving the P3 HUB75 matrix, with
  INMP441 audio input and a mode button.

Libraries: Adafruit GFX + ST7789 (TFT preview), `ESP32-HUB75-MatrixPanel-I2S-DMA`
(matrix), `links2004/WebSockets` (event-driven client with auto-reconnect), and
ArduinoJson.

### Rendering

All drawing happens into an in-RAM **64x64 RGB565 canvas** — the single source of
truth. Every frame:

1. Blit current album art into the canvas (or all black if idle/disconnected).
2. Overlay the progress bar (below).
3. Hand the canvas to the active **output driver**.

Output drivers implement one interface (`begin()`, `show(const uint16_t* canvas)`,
`showBlack()`, optional `setBrightness(uint8_t)`):

- **`TftPreviewOutput`:** nearest-neighbor **2x** scale → 128x128, centered
  on the 240x135 ST7789. 135−128 = 7 → 3px top / 4px bottom black bars; 240−128 =
  112 → 56px black bars left/right. Integer scale + nearest neighbor = pixel-exact
  preview of what the matrix will show.
- **`Hub75Output`:** blit the canvas 1:1 to the matrix via the HUB75 DMA
  library. Selected by a PlatformIO build flag; nothing else changes.

The audio-reactive ESP32-S3 dev-board build adds a pushbutton mode cycle:

1. **Art:** album art + progress bar.
2. **ArtBass:** album art + progress bar, with HUB75 brightness boosted by
   smoothed bass energy.
3. **SoundBars:** black background with 16 audio bars and white peak decay;
   the progress bar remains visible when duration is known.

Modes reset to Art on reboot. Idle/disconnected and artwork-loading states ignore
the selected visual mode and stay black/spinner as before.

### Progress bar

- Bottom **2 rows** (y = 62, 63), **white** (0xFFFF), filled left→right:
  `fill_px = round(position / duration * 64)`, overlaid on the art.
- If the current art's `separator` flag is set (light artwork at the bottom),
  the entire bottom **3 rows** (y = 61–63) are blacked out full-width first, and
  the white fill is drawn on top — both the bar and its empty track stay
  readable on white album art.
- `duration` missing/0 → no bar (art only).
- **Artwork loading** (`art_pending` in the state frame): black canvas with an
  Apple-style spinner — 8 gray spokes (radius 6→13 from center), brightness
  rotating counter-clockwise (~0.8s per revolution, bright head with fading
  tail), progress bar still drawn. Ends when a state with `art_pending: false`
  arrives.
- **Local interpolation:** the server sends `position`, `duration`, `ts`. While
  `playing`, the firmware advances position every frame using `millis()` since the
  last `state` frame, clamped to `duration`. Each incoming `state` re-syncs it —
  smooth motion with zero network chatter.

### Cover transitions

`src/cover_transition.cpp`, ~30 fps while something moves:

- A new cover crossfades from whatever is on screen over `fade_ms`. Covers that
  arrive while the display is black, loading or in another visual mode appear at
  once.
- While `mixing` is set, the current cover pulses slowly with a band of light
  sweeping across. This gives way to the incoming cover as it dissolves in.
- When a mix ends before its long fade has, the rest is sped up to `fade_ms`.

### Connection state machine

```
BOOT → WIFI_CONNECTING → WS_CONNECTING → CONNECTED
         ▲    │(retry forever)  │(fixed 2s interval, forever)
         └────┴─────────────────┴── any drop → black screen, retry
```

A WebSocket ping/pong heartbeat (15s interval, 2 missed pongs → reconnect)
detects a silently dead server, e.g. the Mac mini being powered off.

- Wi-Fi credentials and server host/port live in `include/secrets.h`
  (git-ignored; `secrets.h.example` is checked in).
- On WS connect the server pushes a full snapshot, so the firmware needs no
  request logic — it is a pure listener.
- **Mac mini off/rebooting** is a non-event: display goes black, the client
  retries forever, and recovers the full state on the next successful connect.

### Over-the-air updates

`src/ota.cpp` (dev-board build) adds firmware updates over the LAN, from the web
UI at `http://albumart.local/` ("Firmware" section) or a terminal:

```
cd firmware
~/.platformio/penv/bin/pio run -t ota              # build + send
OTA_HOST=192.168.1.50 ~/.platformio/penv/bin/pio run -t ota   # if mDNS fails
```

The device must be flashed over USB once with an OTA-capable build. For the web
UI, the file to pick is `.pio/build/hub75-p3-s3-devkit/firmware.bin`. That file
contains the WiFi password from `secrets.h`: don't share it.

- **Transfer:** `POST /update` with the image as the raw body and an `X-OTA: 1`
  header. There is no password, so anyone on the LAN can update the display; the
  header only stops other websites from doing it through a visitor's browser.
  The display shows an arrow and a progress bar meanwhile.
- **Slots:** the image goes to the inactive one of the two 3.2 MB app slots, and
  is only made bootable after its checksum verifies. A failed or interrupted
  upload leaves the running build untouched.
- **Trial and rollback:** a new build boots on trial. It is confirmed once
  `loop()` has run for 30 s with WiFi up; the Mac mini service doesn't need to be
  reachable. Any reset before that makes the bootloader return to the previous
  build, and a build that isn't confirmed 3 minutes after boot resets itself.
  So **don't restart or unplug the display during the trial**, or the update is
  undone. New uploads are refused (409) until the trial ends.
- **Status:** `GET /status` reports `version` (`git describe`), `build` (MD5 of
  the running image, equal to that of its `firmware.bin`) and `pending` (on
  trial).

### Idle behavior

Nothing playing, or no server → solid black canvas. TFT backlight stays on for
now; on the matrix, black pixels = LEDs off anyway.

---

## HUB75 matrix wiring

Build the Feather matrix firmware with `pio run -e hub75-p3`, or the ESP32-S3
dev-board audio-reactive firmware with `pio run -e hub75-p3-s3-devkit`. Both use
the same 64x64 canvas as the TFT preview and drive the P3 panel 1:1 through the
`ESP32-HUB75-MatrixPanel-I2S-DMA` library.

| Panel signal | Feather ESP32-S3 Reverse TFT pin |
| --- | --- |
| R1 | D5 / GPIO5 |
| G1 | D6 / GPIO6 |
| B1 | D9 / GPIO9 |
| R2 | D10 / GPIO10 |
| G2 | D11 / GPIO11 |
| B2 | D12 / GPIO12 |
| A | D13 / GPIO13 |
| B | A4 / GPIO14 |
| C | A3 / GPIO15 |
| D | A2 / GPIO16 |
| E | A1 / GPIO17 |
| LAT / STB | A0 / GPIO18 |
| OE | RX / GPIO38 |
| CLK | TX / GPIO39 |
| GND | Any Feather GND, tied to matrix power-supply GND |

This panel is marked `P3(2121)64X64-32S-6.0` and its connector exposes
`A/B/C/E`, plus a row-select line mislabeled as `GND`/`GRD` where `D` normally
appears. Connect that mislabeled pin as `D`; do not tie it to ground. The real
ground pins are the other `GND` pins shown on the connector.

ESP32-S3 dev-board HUB75 wiring:

| Panel signal | ESP32-S3 dev board pin |
| --- | --- |
| R1 | GPIO4 |
| G1 | GPIO5 |
| B1 | GPIO6 |
| R2 | GPIO7 |
| G2 | GPIO15 |
| B2 | GPIO16 |
| A | GPIO17 |
| B | GPIO18 |
| C | GPIO8 |
| D | GPIO9, to the panel pin mislabeled `GND`/`GRD` |
| E | GPIO10 |
| LAT / STB | GPIO11 |
| OE | GPIO12 |
| CLK | GPIO13 |
| GND | ESP32 GND, tied to matrix power-supply GND |

ESP32-S3 dev-board INMP441 + button wiring:

| Module signal | ESP32-S3 dev board pin |
| --- | --- |
| INMP441 VDD | 3V3 |
| INMP441 GND | GND |
| INMP441 SCK | GPIO35 |
| INMP441 WS | GPIO36 |
| INMP441 SD | GPIO37 |
| INMP441 L/R | GND |
| Pushbutton | GPIO21 to GND |

The panel must be powered from a proper external 5V supply; do not power it from
the controller. A 64x64 P3 panel can draw roughly 3–4A at full white. Tie the
matrix supply ground and controller ground together. If the panel is unstable with
3.3V GPIO, add a 74AHCT245/74HCT245 level shifter between the controller and
HUB75E signals.

No changes to the Python service or WebSocket protocol.

## Repository layout

```
design.md            this file
firmware/            PlatformIO project (ESP32-S3)
  platformio.ini
  src/main.cpp
  include/secrets.h.example
service/             Python service (uv project)
  pyproject.toml / uv.lock
  airplay_art/main.py
  config.example.yaml
  launchd/com.romeluis.airplay-art.plist
```
