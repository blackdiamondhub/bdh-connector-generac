# Changelog

## 0.1.0b3

Fix: the exercise time from Mobile Link was read as UTC.

- Mobile Link's schedule field `timeUtc` is wall time on the generator's controller
  (site time), not UTC. Sun Peaks reads `12:02` and exercises at 19:02 UTC (12:02 PM MST);
  0.1.0b2 expected 12:02 UTC (5:02 AM at the lodge), so it would have shown the wrong
  next exercise and reported a missed exercise every Sunday. Each occurrence is now placed
  on its site-local date with zoneinfo, so daylight saving keeps the same wall time.
- The sample generator exercises at 12:02 PM site time, like a real controller.
- Examples in the exercise day and time setting now say Sun 12:02 PM.

## 0.1.0b2

Fix: the live Mobile Link sign-in never completed.

- Auth0 sets its device cookies (`did`, `did_compat`) on every answer, including
  the token endpoint's `use_dpop_nonce` 400. The code exchange's nonce retry then
  carried them, and the connector's own guard refused the request
  (`ForbiddenRequest cookie step`). Token requests (the code exchange, its nonce
  retry and every refresh) now start from an empty cookie jar. The guard is unchanged.
- A failed sign-in logs the error class, the HTTP status and a fixed detail word
  (for example `ForbiddenRequest cookie step`), never vendor text or a secret.
- The test fakes now model what the vendor does live: device cookies on every Auth0
  answer, a new DPoP nonce with each token, and a load-balancer cookie on Mobile Link
  answers.

## 0.1.0b1

First beta: Sun Peaks side by side with Home Assistant.

- Reads the generator from Generac Mobile Link (its own Auth0 sign-in, DPoP,
  read-only transport with four pinned GETs; `exerciseNow` and every write
  refused before any I/O).
- Reports `generator/1` plus `generac.generator/1` (protection hours, status
  text, alarm label, exercise minutes, link, plan).
- Signals: fault, switched off and battery/charger warnings urgent after two
  reads; warnings, low battery (two distinct reports while Ready), not heard,
  lost connection (check at 30 min, problem at 6 h), maintenance, sign-in
  problems, and the weekly exercise (missed, failed, unconfirmed, unscheduled).
- Notes: exercise OK, engine running and stopped outside the exercise, a
  one-time sign-in problem note.
- Survives any error in a pass; no repeat notes or false alerts after a restart.
