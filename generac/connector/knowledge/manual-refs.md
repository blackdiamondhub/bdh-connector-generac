# Owner's manual references for the how-tos

**Status: pending.** The how-to steps in `copy.py` (`HOWTO_*`) and the battery
or charger warning match (`is_battery_alarm`: "batter" / "charg" in the alarm
label) must be checked against the generator's controller owner's manual
before 0.1.0b1 is released (plan §3.2, §8.1). Record the manual's edition and
the page for each item here, then change the status line to `Status: checked`.

The release workflow's `manual-gate` job refuses to publish while this file
says `Status: pending` (pinned by `generac/tests/test_release_gate.py`).

Manual to use: the owner's manual for the Guardian RG048 liquid-cooled home
standby generator family (Evolution controller). The edition still has to be
identified from the unit's model and serial (the Generac product support
lookup); it is not reachable from a plain web search.

| How-to / rule | Manual section | Page | Checked |
|---|---|---|---|
| `HOWTO_AUTO` (put back in AUTO) | | | no |
| `HOWTO_FAULT` (clear a fault) | | | no |
| `HOWTO_WARNING` | | | no |
| `HOWTO_BATTERY` | | | no |
| `HOWTO_SERVICE` | | | no |
| `HOWTO_EXERCISE` (schedule) | | | no |
| Warning labels naming the battery or charger | warnings list | | no |

Manual edition: _(to fill in)_
