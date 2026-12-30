"""Send the firmware to the display over the network: `pio run -t ota`.

Loaded by PlatformIO (extra_scripts), and also runnable directly with a prebuilt
image: `python3 scripts/ota.py path/to/firmware.bin`. The display is found at
albumart.local; set OTA_HOST=<ip>[:port] to override. See ../../design.md
"Over-the-air updates".
"""

import hashlib
import http.client
import json
import os
import sys
import time

DEFAULT_HOST = "albumart.local"
CHUNK = 16 * 1024
REBOOT_GRACE_S = 3  # the old build is gone by then
# A bad build gets 3 minutes on the device before it is rolled back.
RETURN_TIMEOUT_S = 5 * 60


class OtaError(Exception):
    pass


def get_status(host, timeout=5):
    conn = http.client.HTTPConnection(host, timeout=timeout)
    try:
        conn.request("GET", "/status")
        return json.loads(conn.getresponse().read())
    finally:
        conn.close()


def send_image(host, image):
    conn = http.client.HTTPConnection(host, timeout=30)
    try:
        conn.putrequest("POST", "/update")
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(len(image)))
        conn.putheader("X-OTA", "1")
        conn.endheaders()
        shown = -1
        for start in range(0, len(image), CHUNK):
            conn.send(image[start : start + CHUNK])
            percent = min(start + CHUNK, len(image)) * 100 // len(image)
            if percent // 10 > shown:
                shown = percent // 10
                print("  %d%%" % percent, flush=True)
        response = conn.getresponse()
        body = response.read().decode(errors="replace")
    except (OSError, http.client.HTTPException) as exc:
        raise OtaError("upload interrupted (%s); the display keeps its current build" % exc)
    finally:
        conn.close()
    if response.status != 200:
        raise OtaError("the display refused the update: %s" % body)


def wait_for_build(host, build):
    time.sleep(REBOOT_GRACE_S)
    deadline = time.monotonic() + RETURN_TIMEOUT_S
    announced = False
    while time.monotonic() < deadline:
        try:
            status = get_status(host)
        except (OSError, http.client.HTTPException, ValueError):
            time.sleep(1)
            continue
        if status.get("build") != build:
            raise OtaError(
                "the new build didn't start properly; the display went back to %s"
                % status.get("version", "the previous one")
            )
        if not status.get("pending"):
            return status
        if not announced:
            announced = True
            print("New build is up, waiting for it to be confirmed (about 30 s)...", flush=True)
        time.sleep(2)
    raise OtaError("the display didn't come back within %d minutes" % (RETURN_TIMEOUT_S // 60))


def update(path, host):
    with open(path, "rb") as f:
        image = f.read()
    build = hashlib.md5(image).hexdigest()

    try:
        status = get_status(host)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise OtaError("can't reach the display at %s (%s). Try OTA_HOST=<ip>." % (host, exc))
    if "build" not in status:
        raise OtaError("the display's firmware can't update itself yet; flash it once over USB")

    print("Updating %s from %s (%d KB)" % (host, status["version"], len(image) // 1024), flush=True)
    send_image(host, image)
    print("Sent. Restarting the display...", flush=True)
    print("Updated to %s." % wait_for_build(host, build)["version"], flush=True)


def run(path):
    try:
        update(path, os.environ.get("OTA_HOST") or DEFAULT_HOST)
    except OtaError as exc:
        print("OTA failed: %s" % exc, file=sys.stderr, flush=True)
        return 1
    return 0


try:
    Import("env")  # noqa: F821 -- provided by PlatformIO
except NameError:
    if len(sys.argv) != 2:
        sys.exit("usage: ota.py firmware.bin")
    sys.exit(run(sys.argv[1]))

env.AddCustomTarget(  # noqa: F821
    "ota",
    "$BUILD_DIR/${PROGNAME}.bin",
    env.VerboseAction(  # noqa: F821
        lambda target, source, env: run(str(source[0])), "Sending $SOURCE over the network"
    ),
    title="OTA update",
    description="Build and send the firmware to the display over the network",
)
