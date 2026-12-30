// Firmware updates over the local network: POST /update on the web UI's
// server, with automatic rollback of builds that don't come up healthy.
// See ../../design.md "Over-the-air updates".
#pragma once

#ifdef AUDIO_REACTIVE

#include <Arduino.h>
#include <WebServer.h>

using OtaProgressFn = void (*)(size_t done, size_t total);
using OtaFailedFn = void (*)();

// Call first thing in setup(): if this boot is a new build's trial run, starts
// the deadline after which it is rolled back.
void otaBegin();

// Adds POST /update. onProgress fires while the image is written; onFailed
// fires if a started update dies and the current build keeps running.
void otaRegister(WebServer& server, OtaProgressFn onProgress, OtaFailedFn onFailed);

// Call from loop(): confirms a trial build once it has proven healthy.
void otaLoop();

// True while the running build is on trial (a reset now rolls it back).
bool otaPending();

const char* otaVersion();  // git describe at build time
String otaBuildId();       // MD5 of the running image == MD5 of its firmware.bin

#endif
