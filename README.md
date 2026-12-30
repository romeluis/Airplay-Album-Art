# AirPlay Album Art

Shows the album art of whatever is AirPlaying to the HomePods and HomeViews on a
64x64 RGB LED matrix, with a white progress bar along the bottom; black when idle. A Python
service on the Mac mini ([service/](service/)) watches the speakers and pushes
frames to an ESP32-S3 ([firmware/](firmware/)). The firmware supports both the
letterboxed TFT preview and the 64x64 P3 HUB75 matrix output.

## Updating the firmware

After one USB flash (`pio run -t upload`), updates go over the local network:
run `pio run -t ota` in `firmware/`, or open `http://albumart.local/` and choose
a `firmware.bin`. Keep the display powered for about a minute afterwards; a build
that doesn't start properly is rolled back automatically. Details:
[Over-the-air updates](design.md#over-the-air-updates).

**Complete system design: [design.md](design.md)**
