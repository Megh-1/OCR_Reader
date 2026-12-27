// The approval tiers Module 7 assigns (app/modules/validation.py approval_tier), and what
// each one looks like. Kept in one place so every screen says the same thing the same way.
export const AUTO_THRESHOLD = 90; // CONFIDENCE_AUTO_APPROVE_THRESHOLD * 100 (app/config.py)

// The one line of language every screen uses for a tier - the sidebar legend, the Results
// table, TierBadge's title attribute. One source, so they can't drift out of sync.
export const TIER_TAGLINE = {
  auto: 'approved automatically',
  spot_check: 'check quickly',
  review: 'needs a person',
};

// Which data-state tone each tier uses (see ui/badge.jsx).
export const TIER_TONE = {
  auto: 'success',
  spot_check: 'warning',
  review: 'danger',
};

export const TIERS = {
  auto: {
    key: 'auto',
    label: 'Auto',
    short: 'Auto',
    blurb: 'Passed its format check and the system is confident (0.90 or higher).',
  },
  spot_check: {
    key: 'spot_check',
    label: 'Spot check',
    short: 'Spot',
    blurb: 'Looks right, but confidence is under 0.90 or there is no format rule to check it against.',
  },
  review: {
    key: 'review',
    label: 'Review',
    short: 'Review',
    blurb: 'Failed its format check, its check digit or the minimum confidence.',
  },
};

export const TIER_ORDER = ['auto', 'spot_check', 'review'];

// Module 7's rejection reasons, said plainly.
export const REASONS = {
  format_invalid: 'Wrong format',
  check_digit_invalid: 'Check digit does not match',
  airport_not_listed: 'Not a listed IATA airport code, airport or city',
  date_invalid: 'Not a real calendar date',
  amount_or_nvd_invalid: 'Not an amount, NVD or NCV',
  hs_code_invalid: 'Not an HS code (6-10 digits)',
  low_confidence: 'Confidence too low',
  enum_missing_regex: 'Template is missing a format rule',
  // page-engine reads (app/modules/page_tiers.py)
  blank: 'Nothing read for this field',
  readers_disagree: 'The readers disagree',
  template_no_match: 'The chosen layout did not match. Check the source or upload the correct layout. If the field is missing, request the complete page.',
  missing_source: 'No visible evidence for this field. Request a complete, readable page.',
  cropped_layout: 'Check this value against the cropped sample before confirming.',
  selected_field: 'Check this selected field before export.',
  not_grounded: 'Not found on the page text',
  single_reader: 'Only one reader answered',
  no_second_reader_value: 'The second reader gave no value',
  grounding_not_checked: 'Not checked against the page text',
  association_not_checked: 'Not checked against its field label',
  // field-aware grounding (app/modules/field_grounding.py)
  field_label_not_found: 'The field label was not found on the page',
  value_in_another_field: 'The value is printed under another field',
  value_not_under_label: 'The value is not under its field label',
  ambiguous_field_position: 'The value could belong to more than one field',
  outside_template_box: 'The value is outside the field box',
  page_words_unreadable: 'The page text could not be read',
  no_validator: 'No rule can check this field',
};

// A failed cross-field check arrives as "cross_check_failed:<the check's label>".
const CROSS_CHECK = 'cross_check_failed:';
export const reasonText = (reason) =>
  reason.startsWith(CROSS_CHECK) ? `Disagrees with other fields (${reason.slice(CROSS_CHECK.length)})` : (REASONS[reason] ?? reason);

// The short badge for a spot check's `why`.
export const WHY_SHORT = {
  no_validator: 'No format rule',
  blank_optional: 'Not found',
  below_auto_threshold: 'Low confidence',
  needs_second_reader: 'No second reader',
  unconfirmed: 'Not confirmed',
};

export const SPOT_WHY = {
  below_auto_threshold: 'Confidence is under 90, so it needs a quick look.',
  no_validator: 'This field has no format rule, so confidence is the only check.',
  needs_second_reader: 'No second reader confirmed this value, so it needs a quick look.',
  unconfirmed: 'The value could not be tied to this field on the page. Check it against the document.',
  blank_optional: 'Nothing was found for this optional value. Confirm it is really absent from the document.',
};

export function tierCounts(fields) {
  const counts = { auto: 0, spot_check: 0, review: 0 };
  for (const f of Object.values(fields ?? {})) if (f.approval_tier in counts) counts[f.approval_tier] += 1;
  return counts;
}
