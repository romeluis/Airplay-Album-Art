"""Prints the build flag that stamps the firmware with its git version."""

import subprocess

try:
    version = subprocess.check_output(
        ["git", "describe", "--always", "--dirty"], text=True, stderr=subprocess.DEVNULL
    ).strip()
except (OSError, subprocess.CalledProcessError):
    version = "unknown"

print("'-DFW_VERSION=\"%s\"'" % version)
