# Manual inputs

Everything here is LaserBond's own published information, entered once and
kept under version control. Nothing is estimated.

## lbl_filings.csv - the source of truth

One row per figure read from an LBL filing: `period` (`1H24` = half-year to
31 Dec 2023, `FY24` = year to 30 Jun 2024), `metric`, `value` (A$),
`precision` and the filing's `source_url`. Coverage: FY16 to FY26 - segment
revenue, EBITDA and (where disclosed) gross margin, group revenue, gross
profit, EBITDA, PBT, NPAT, the Gateway associate share and the
economic-dependency note (revenue from the two OEM customers, Weir and
FLSmidth).

`precision = exact` means the figure is printed to the dollar in the filing.
The few `rounded_*` rows are figures a filing only gives in $m.

**Check it:** `lbl-tracker verify-filings` downloads every cited filing and
confirms each exact figure is literally present in the document text
(255 of 255 on 2026-12-03). Run it after adding rows.

**Adding a result:** append the new half's rows (first half from the
Appendix 4D segment note, full year from the annual report), then run
`lbl-tracker verify-filings` and `lbl-tracker history`. If a filing restates
a comparative, append the restated figure - later rows win.

## lbl_segment_history.csv - derived, do not edit

Written by `lbl-tracker history` from the table above: one row per fiscal
half. First halves are as reported; second halves are the full year minus
the first half (`basis = derived`), which is arithmetic on two reported
figures. The command refuses to write if segments do not sum to the group.

## lbl_guidance.csv

Every numeric range or explicit statement management has given for a
future half, with the announcement URL. `basis = range` rows condition the
forecast for that half; `statement` rows are shown for reference only.

## lbl_tech_schedule.csv

Laser-cell deliveries expected in a future half. `basis = assumption` marks
figures that are ours rather than the company's (value and timing of the
second Komatsu cell) - edit them as announcements firm up.
