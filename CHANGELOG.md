# Changelog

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
