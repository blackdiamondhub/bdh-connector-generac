# Owner's manual references for the how-tos

**Status: verified.** Every how-to step in `copy.py` (`HOWTO_*`) that names a
control, screen, menu or procedure on the generator, and the battery or charger
warning match (`is_battery_alarm`: "batter" / "charg" in the alarm label), was
checked against the owner's manual below. Steps the manual doesn't support were
reworded to match it or removed (plan §3.2, §8.1).

The release workflow's `manual-gate` job runs `scripts/manual-gate.sh`, which
refuses to publish unless this file exists, carries the exact verified marker
above, names the manual edition, and every row below has a page and `yes`
(pinned by `generac/tests/test_release_gate.py`).

Generator: the Sun Peaks unit, a Generac Protector series 48 kW, 4.5 L
liquid-cooled home standby generator (model number kept out of the repo: the
identifier guard treats it as identifying). The manual covers the 48/60/80 kW
4.5 L units and their control panel; it doesn't name the controller
generation. Page numbers are the manual's printed page numbers (PDF page
minus 4).

Manual edition: Generac Owner's Manual, Spark-Ignited Stationary Generators, 48 kW / 60 kW / 80 kW 4.5L, Part No. A0000253468 Rev. B (07/06/2020)

Source: https://www.generac.com/globalassets/products/residential/standby-generators/owners-manual/48kw-60kw-80kw-4.5l-protector-standby-generator-owners-manual.pdf

| How-to / rule | Manual section | Page | Checked |
|---|---|---|---|
| `HOWTO_AUTO`: lift the viewing window | Opening the Viewing Window | 10 | yes |
| `HOWTO_AUTO`: press AUTO; screen shows Ready to Run | Control Panel Interface; Using the AUTO/OFF/MANUAL Interface (HOME screen) | 17, 18 | yes |
| `HOWTO_FAULT`: read the alarm on the controller screen | Using the AUTO/OFF/MANUAL Interface (HOME screen); Alarms and Warnings | 18, 20 | yes |
| `HOWTO_FAULT`: low oil is a simple cause (check level, add oil) | Troubleshooting Controller Alarms (LOW OIL PRESSURE) | 36 | yes |
| `HOWTO_FAULT`: clear the alarm with OFF, then ENTER | Using the AUTO/OFF/MANUAL Interface (HOME screen) | 18 | yes |
| `HOWTO_FAULT` / `HOWTO_AUTO`: back in AUTO | Automatic Sequence of Operation; Return to Service | 21, 37 | yes |
| `HOWTO_WARNING`: fix and clear only if trained, else the dealer | Alarms and Warnings (NOTE: contact an IASD) | 20 | yes |
| `HOWTO_BATTERY`: the charger runs from utility power | Battery Charger; Alarms and Warnings (Charger Missing AC) | 21, 20 | yes |
| `HOWTO_BATTERY`: BATTERY menu shows Good, Inspect Battery or Check Battery | Navigation Menu (Figure 4-2) | 19 | yes |
| `HOWTO_BATTERY`: replace if Check Battery, else the dealer | Troubleshooting Controller Alarms (LOW BATTERY) | 36 | yes |
| `HOWTO_SERVICE`: yearly service | Service Schedule (Schedule A: every year or 125 hours) | 25 | yes |
| `HOWTO_SERVICE`: reminder cleared with ENTER after the service | Troubleshooting Controller Alarms (SERVICE SCHEDULE A/B/C) | 36 | yes |
| `HOWTO_EXERCISE`: exercises only in AUTO | Using the AUTO/OFF/MANUAL Interface; Exercise | 18, 21 | yes |
| `HOWTO_EXERCISE`: date, time and exercise day on the controller (EDIT menu) | Navigation Menu (Figure 4-2); Exercise Time | 18, 19, 20 | yes |
| `HOWTO_EXERCISE`: asks for the date and time after the battery is disconnected | Changing Date/Time | 20 | yes |
| `HOWTO_OUTAGE`: starts by itself in AUTO when utility power fails | Automatic Sequence of Operation (Utility Failure) | 21 | yes |
| `HOWTO_OUTAGE`: a fault, low battery or charger warning: call the dealer | Troubleshooting Controller Alarms | 36 | yes |
| Battery and charger warnings are warnings, not alarms: Low Battery, Battery Problem, Charger Warning, Charger Missing AC (all contain "batter" or "charg") | Alarms and Warnings (warning list); Navigation Menu (Figure 4-2) | 20, 19 | yes |
| Why a battery or charger warning is urgent: the engine may not crank on a discharged battery | Troubleshooting (Engine does not crank); Battery Requirements | 35, 7 | yes |

Not controller items, so not in this manual: `HOWTO_ONLINE` (the Mobile Link
link) and `HOWTO_SIGNIN` (the Mobile Link app sign-in), and the Mobile Link app
step of `HOWTO_EXERCISE`.
