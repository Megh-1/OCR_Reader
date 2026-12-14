// Plain words for the advisory flags of app/modules/page_quality.py. "rotated_to_upright" is not a warning: it says what was done.
const WARNINGS = {
  orientation_uncertain: 'it may be sideways or upside down',
  possibly_blurry: 'it may be blurred',
  low_resolution: 'low resolution',
  dark: 'the page is dark',
  low_contrast: 'low contrast',
  skewed: 'the page is tilted',
};

export const scanWarnings = (flags = []) => flags.map((f) => WARNINGS[f]).filter(Boolean);
