# airplay-art service

Runs on the Mac mini. Monitors the HomePods and HomeViews via pyatv and pushes 64x64 album art
+ playback state to the ESP32 display over WebSocket. Full design: [../design.md](../design.md).

```
uv sync
cp config.example.yaml config.yaml   # optional; the defaults find every speaker
uv run airplay-art
```

HomeViews need pairing once, with a PIN they show on screen (HomePods don't):

```
uv run airplay-art pair
```

Tests: `uv run pytest`

On the Mac mini this runs under Home Server (log:
`~/.homeserver/logs/airplay-art.log`). To run it under launchd instead, see
`launchd/com.romeluis.airplay-art.plist`.
