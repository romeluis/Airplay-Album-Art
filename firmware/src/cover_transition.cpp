#include "cover_transition.h"

#include <math.h>
#include <string.h>

static constexpr uint32_t kFull = 256;
static constexpr uint32_t kEffectEaseMs = 700;
static constexpr uint32_t kSweepMs = 2600;  // one pass of the light band
static constexpr uint32_t kPulseMs = 1800;
static constexpr int kPulseDepth = 56;      // of 256: how far the cover dims
static constexpr int kSweepHalfWidth = 14;  // px, along the diagonal
static constexpr int kSweepGain = 110;      // of 256: brightness added at the centre

static uint16_t blend565(uint16_t a, uint16_t b, uint32_t t) {
  int ar = a >> 11, ag = (a >> 5) & 0x3F, ab = a & 0x1F;
  int br = b >> 11, bg = (b >> 5) & 0x3F, bb = b & 0x1F;
  int r = ar + ((br - ar) * (int)t + 128) / 256;
  int g = ag + ((bg - ag) * (int)t + 128) / 256;
  int bl = ab + ((bb - ab) * (int)t + 128) / 256;
  return (uint16_t)((r << 11) | (g << 5) | bl);
}

static uint32_t smoothstep256(uint32_t t) {
  float x = t / 256.0f;
  return (uint32_t)lroundf(x * x * (3.0f - 2.0f * x) * 256.0f);
}

void CoverTransition::setCover(const uint16_t* cover, uint32_t nowMs, uint32_t fadeMs) {
  if (fadeMs == 0) {
    memcpy(to_, cover, sizeof(to_));
    fading_ = false;
    return;
  }
  uint32_t t = progress(nowMs);
  for (int i = 0; i < CANVAS_PX; i++) {
    from_[i] = blend565(from_[i], to_[i], t);
  }
  memcpy(to_, cover, sizeof(to_));
  fading_ = true;
  fadeStartMs_ = nowMs;
  fadeMs_ = fadeMs;
  fadeBase_ = 0;
}

void CoverTransition::setMixing(bool mixing, uint32_t nowMs, uint32_t fadeMs) {
  if (mixing == mixing_) return;
  effectBase_ = effectLevel(nowMs);
  effectChangedMs_ = nowMs;
  if (mixing && effectBase_ == 0) effectStartMs_ = nowMs;
  mixing_ = mixing;

  if (!mixing && fading_) {
    uint32_t elapsed = nowMs - fadeStartMs_;
    if (elapsed < fadeMs_ && fadeMs_ - elapsed > fadeMs) {
      fadeBase_ += (kFull - fadeBase_) * elapsed / fadeMs_;
      fadeStartMs_ = nowMs;
      fadeMs_ = fadeMs > 0 ? fadeMs : 1;
    }
  }
}

void CoverTransition::finish() { fading_ = false; }

uint32_t CoverTransition::progress(uint32_t nowMs) const {
  if (!fading_) return kFull;
  uint32_t elapsed = nowMs - fadeStartMs_;
  if (elapsed >= fadeMs_) return kFull;
  return smoothstep256(fadeBase_ + (kFull - fadeBase_) * elapsed / fadeMs_);
}

uint32_t CoverTransition::effectLevel(uint32_t nowMs) const {
  uint32_t step = (nowMs - effectChangedMs_) * kFull / kEffectEaseMs;
  if (nowMs - effectChangedMs_ >= kEffectEaseMs) step = kFull;
  if (mixing_) return effectBase_ + step < kFull ? effectBase_ + step : kFull;
  return effectBase_ > step ? effectBase_ - step : 0;
}

bool CoverTransition::animating(uint32_t nowMs) const {
  return progress(nowMs) < kFull || effectLevel(nowMs) > 0;
}

void CoverTransition::render(uint16_t* canvas, uint32_t nowMs) const {
  uint32_t t = progress(nowMs);
  if (t >= kFull) {
    memcpy(canvas, to_, sizeof(to_));
  } else {
    for (int i = 0; i < CANVAS_PX; i++) canvas[i] = blend565(from_[i], to_[i], t);
  }
  // The effect gives way to the incoming cover as that dissolves in.
  uint32_t level = effectLevel(nowMs);
  if (fading_) level = level * (kFull - t) / kFull;
  if (level > 0) renderEffect(canvas, nowMs, level);
}

// A slow brightness pulse with a soft band of light crossing diagonally.
void CoverTransition::renderEffect(uint16_t* canvas, uint32_t nowMs, uint32_t level) const {
  uint32_t t = nowMs - effectStartMs_;
  float phase = (t % kPulseMs) * (2.0f * (float)M_PI / kPulseMs);
  int dim = (int)lroundf(kPulseDepth * 0.5f * (1.0f - cosf(phase)));
  int gains[CANVAS_W + CANVAS_H - 1];  // per diagonal, 256 = unchanged
  int span = CANVAS_W + CANVAS_H - 1 + 2 * kSweepHalfWidth;
  int centre = (int)((t % kSweepMs) * span / kSweepMs) - kSweepHalfWidth;
  for (int d = 0; d < CANVAS_W + CANVAS_H - 1; d++) {
    int distance = d > centre ? d - centre : centre - d;
    int light = distance < kSweepHalfWidth
                    ? kSweepGain * (kSweepHalfWidth - distance) / kSweepHalfWidth
                    : 0;
    gains[d] = 256 + (light - dim) * (int)level / 256;
  }
  for (int y = 0; y < CANVAS_H; y++) {
    for (int x = 0; x < CANVAS_W; x++) {
      uint16_t c = canvas[y * CANVAS_W + x];
      int gain = gains[x + y];
      int r = (c >> 11) * gain / 256, g = ((c >> 5) & 0x3F) * gain / 256, b = (c & 0x1F) * gain / 256;
      if (r > 31) r = 31;
      if (g > 63) g = 63;
      if (b > 31) b = 31;
      canvas[y * CANVAS_W + x] = (uint16_t)((r << 11) | (g << 5) | b);
    }
  }
}
