#ifdef AUDIO_REACTIVE

#include "ota.h"

#include <Update.h>
#include <WiFi.h>
#include <esp_ota_ops.h>
#include <esp_timer.h>

#ifndef FW_VERSION
#define FW_VERSION "unknown"
#endif

// A trial build must run loop() with WiFi up for kConfirmAfterMs, and get
// there within kTrialDeadlineMs of booting.
static constexpr uint32_t kConfirmAfterMs = 30 * 1000;
static constexpr uint32_t kTrialDeadlineMs = 3 * 60 * 1000;

// Arduino marks every image valid before setup() runs unless this returns true,
// which would defeat rollback. C linkage: overrides a weak symbol in a .c file.
extern "C" bool verifyRollbackLater() { return true; }

static bool trialPending = false;
static esp_timer_handle_t trialTimer = nullptr;

// Resetting while the image is still unconfirmed makes the bootloader go back
// to the previous one. Runs in the esp_timer task, so a hung setup() or loop()
// can't block it.
static void onTrialDeadline(void*) { esp_restart(); }

void otaBegin() {
  esp_ota_img_states_t state;
  if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) != ESP_OK ||
      state != ESP_OTA_IMG_PENDING_VERIFY) {
    return;
  }
  trialPending = true;
  Serial.println("ota: new build on trial");

  esp_timer_create_args_t args = {};
  args.callback = onTrialDeadline;
  args.name = "ota-trial";
  if (esp_timer_create(&args, &trialTimer) != ESP_OK ||
      esp_timer_start_once(trialTimer, (uint64_t)kTrialDeadlineMs * 1000) != ESP_OK) {
    Serial.println("ota: could not start the trial timer");
  }
}

void otaLoop() {
  if (!trialPending) return;
  static const uint32_t startMs = millis();
  if (millis() - startMs < kConfirmAfterMs || WiFi.status() != WL_CONNECTED) return;

  esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
  if (err != ESP_OK) {
    // Leave the trial running: the deadline restarts into the previous build.
    static bool logged = false;
    if (!logged) Serial.printf("ota: confirm failed: %s\n", esp_err_to_name(err));
    logged = true;
    return;
  }
  trialPending = false;
  if (trialTimer) esp_timer_stop(trialTimer);
  Serial.println("ota: build confirmed");
}

bool otaPending() { return trialPending; }

const char* otaVersion() { return FW_VERSION; }

String otaBuildId() { return ESP.getSketchMD5(); }  // cached after the first call

namespace {

// Takes the image as a raw request body. Not a multipart form: WebServer's
// multipart reader waits forever on a sender that vanished, freezing the
// display, while its raw reader times out and reports RAW_ABORTED.
class UpdateHandler : public RequestHandler {
 public:
  UpdateHandler(OtaProgressFn onProgress, OtaFailedFn onFailed)
      : onProgress_(onProgress), onFailed_(onFailed) {}

  bool canHandle(HTTPMethod method, String uri) override {
    return method == HTTP_POST && uri == "/update";
  }

  bool canRaw(String uri) override { return uri == "/update"; }

  void raw(WebServer& server, String, HTTPRaw& raw) override {
    switch (raw.status) {
      case RAW_START:
        start(server);
        break;
      case RAW_WRITE:
        // After an error the rest of the body is read and dropped, so the
        // sender gets to see the response.
        if (!writing_) break;
        if (Update.write(raw.buf, raw.currentSize) != raw.currentSize) {
          fail(400, Update.errorString());
          break;
        }
        onProgress_(raw.totalSize, total_);
        break;
      case RAW_END:
        break;  // handle() finishes the job
      case RAW_ABORTED:
        if (writing_) fail(400, "upload interrupted");
        errorCode_ = 0;  // no response is sent for an aborted request
        break;
    }
  }

  bool handle(WebServer& server, HTTPMethod, String) override {
    if (writing_ && !Update.end()) fail(400, Update.errorString());

    if (!writing_) {
      int code = errorCode_ ? errorCode_ : 400;
      server.send(code, "text/plain", errorCode_ ? error_ : "send the .bin as the raw body");
      errorCode_ = 0;
      return true;
    }

    writing_ = false;
    Serial.println("ota: image verified, restarting");
    server.send(200, "application/json", "{\"build\":\"" + Update.md5String() + "\"}");
    delay(100);  // let the response flush before rebooting
    server.client().stop();
    delay(100);
    ESP.restart();
    return true;
  }

 private:
  void start(WebServer& server) {
    writing_ = false;
    errorCode_ = 0;
    // Browsers only send a custom header cross-site after a CORS preflight,
    // which this server doesn't grant: keeps random websites from flashing us.
    if (server.header("X-OTA") != "1") {
      reject(403, "missing X-OTA: 1 header");
      return;
    }
    // The other slot holds the build we would roll back to.
    if (trialPending) {
      reject(409, "current build is still on trial, try again in a minute");
      return;
    }
    total_ = server.clientContentLength();
    if (!Update.begin(total_, U_FLASH)) {
      reject(400, Update.errorString());
      return;
    }
    Serial.printf("ota: receiving %u bytes\n", (unsigned)total_);
    writing_ = true;
    onProgress_(0, total_);
  }

  void reject(int code, const char* error) {
    errorCode_ = code;
    error_ = error;
    Serial.printf("ota: %s\n", error);
  }

  void fail(int code, const char* error) {
    reject(code, error);
    writing_ = false;
    Update.abort();
    onFailed_();
  }

  OtaProgressFn onProgress_;
  OtaFailedFn onFailed_;
  bool writing_ = false;
  size_t total_ = 0;
  int errorCode_ = 0;
  String error_;
};

}  // namespace

void otaRegister(WebServer& server, OtaProgressFn onProgress, OtaFailedFn onFailed) {
  static const char* headers[] = {"X-OTA"};
  server.collectHeaders(headers, 1);
  server.addHandler(new UpdateHandler(onProgress, onFailed));
  Serial.printf("ota: running %s (%s)\n", otaVersion(), otaBuildId().c_str());
}

#endif
