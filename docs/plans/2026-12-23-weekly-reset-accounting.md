# Keep the daily allowance across a weekly reset

Cause: a weekly window that reset during the local day discarded that day's opening, so the route stayed unavailable until the next midnight even with fresh readings on both sides.

Modify **All-use daily allowance** and **Uncertain consumption** at the operator status/publish and admission seams. The stored opening is restated in the new window's scale (opening less 100), so the stored format does not change.

## All-use daily allowance

- WHEN the weekly window resets during the local day between fresh readings of the same account on adjoining windows, THEN daily use counts the old window's whole capacity less the opening, never the last reading before the reset, plus the new window's use.
- WHEN a runtime without rollover accounting shares the store after a bracketed reset, THEN it computes the same daily use or withholds permission.

## Uncertain consumption

- WHEN the readings around a weekly reset are too far apart, their windows do not join or the billing organization differs, THEN the day stays unknown.
- WHEN a day that already lost its opening receives a fresh pair of readings around a weekly reset, THEN the day stays unknown.
- WHEN a reading from the ended window arrives after the reset was accepted, even one repeating an earlier reading, THEN daily permission is withheld.
