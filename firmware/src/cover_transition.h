// Album cover display: crossfades between covers, and the "mixing" animation
// shown while Automix blends into a track whose cover isn't known yet.
// Hardware-independent. See ../../design.md "Cover transitions".
#pragma once

#include <stdint.h>

#include "canvas.h"

class CoverTransition {
 public:
  // New cover (CANVAS_PX RGB565). Fades from whatever is visible right now, so
  // a cover arriving mid-fade doesn't jump. fadeMs 0 = show at once.
  void setCover(const uint16_t* cover, uint32_t nowMs, uint32_t fadeMs);

  // Mixing on/off, with the fade length that currently applies. When a mix ends
  // during a long fade, the rest of the fade is sped up to that length.
  void setMixing(bool mixing, uint32_t nowMs, uint32_t fadeMs);

  // Skip any running fade, e.g. while the cover isn't on screen.
  void finish();

  // True while the picture changes over time and needs drawing every frame.
  bool animating(uint32_t nowMs) const;

  void render(uint16_t* canvas, uint32_t nowMs) const;

 private:
  // Fade progress, 0 (old cover) .. 256 (new cover).
  uint32_t progress(uint32_t nowMs) const;
  // Strength of the mixing effect, 0..256; eases in and out.
  uint32_t effectLevel(uint32_t nowMs) const;
  void renderEffect(uint16_t* canvas, uint32_t nowMs, uint32_t level) const;

  uint16_t from_[CANVAS_PX] = {};
  uint16_t to_[CANVAS_PX] = {};
  bool fading_ = false;
  uint32_t fadeStartMs_ = 0;
  uint32_t fadeMs_ = 0;
  uint32_t fadeBase_ = 0;  // progress at fadeStartMs_ (after a speed-up)

  bool mixing_ = false;
  uint32_t effectChangedMs_ = 0;
  uint32_t effectBase_ = 0;  // level at effectChangedMs_
  uint32_t effectStartMs_ = 0;
};
