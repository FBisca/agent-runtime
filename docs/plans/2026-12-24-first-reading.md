# Open the allowance on the first reading

Modify **All-use daily allowance** and **Uncertain consumption** through the existing
managed controls (publish an observation, read status). Check both providers with
a synthetic local day and reuse the tests for carries, resets and independent reserves.

- WHEN no earlier balance exists, THEN the first trustworthy weekly reading opens
  the local day even at 21:00. Usage before that reading is outside the daily count.
  Every later increase, including manual use, counts. Reserves apply immediately.
- WHEN an older monitor kept only today's latest reading with no opening, THEN the
  next compatible publication counts from that retained reading, not an invented midnight.
- WHEN an earlier balance is usable, THEN charge the whole gap as before.
- WHEN current evidence is absent, stale or disputed, or a binding changes, THEN
  never use the fallback to restore permission or reset a spent allowance.
