# Keep the daily allowance across sleep

Cause: a day opened only from a midnight reading or one inside the freshness limit before it, so a machine asleep over midnight left both providers unavailable for the whole day.

Modify **All-use daily allowance** and **Uncertain consumption** at the operator status/publish seam. The stored opening keeps its format; a `carried` mark lets a later organization conflict withdraw it. A day already stored as unknown stays unknown. The freshness limit still applies to the current reading, and the readings around a weekly reset keep it.

Accepted limit: use that falls and grows back entirely while nothing reads it is not seen.

## All-use daily allowance

- WHEN the first reading of a local day follows a reading of an earlier day past its freshness limit, in the same weekly window with no lower use and no conflicting organization readings since, THEN all use since that reading counts toward the new day, for as long as the current reading is fresh.

## Uncertain consumption

- WHEN the newest reading of an earlier day bounds consumption across midnight in the same weekly window, THEN the estimate includes all consumption since that reading.
- WHEN that earlier reading was disputed, is in another weekly window or shows more use than the first reading of the day, or the organization readings since it conflict, THEN the day stays unknown.
- WHEN an organization conflict or contradicting weekly evidence from after an earlier-day opening arrives once the day has opened, THEN daily permission is withheld.
