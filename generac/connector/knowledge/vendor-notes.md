# Mobile Link: what the connector relies on

Everything here comes from binarydev/ha-generac v0.5.7, the Mobile Link web
app bundle and the Sun Peaks Home Assistant history (read-only, 2026-11-28 to
2026-12-08). Items marked **day 1** are confirmed on the first live read at
Sun Peaks and recorded here then.

## Hosts and sign-in

- API: `https://app.mobilelinkgen.com/api`, bearer token with DPoP.
- Sign-in: Auth0 at `auth.ecobee.com`. `GET /authorize` (PKCE, `dpop_jkt`) →
  `POST /u/login/identifier` → `POST /u/login/password` → `GET /authorize/resume`
  → the app's custom-scheme callback (never fetched) → `POST /oauth/token`.
- The refresh token lasts about 90 days and refreshes don't extend it, so the
  connector signs in again after 85 days, 03:00–05:00 site time.
- The account tolerates many concurrent sign-ins (Stefan's phone app and HA use
  it too). The connector does its own sign-in and never copies another
  client's refresh token or DPoP key: rotation would break one of them.

## Routes (the only four the transport allows)

| Route | Use | Cadence |
|---|---|---|
| `GET v5/Apparatus/list` | find the generator (type 0) | start, then 12 h |
| `GET v5/Apparatus/details/{id}` | status and readings | 5 min; 1 min in the exercise window; 2 min while running |
| `GET v1/Apparatus/statusHistory/{id}?pageNumber&pageSize` | exercise evidence | hourly, pages of 20 (**day 1**: bearer access) |
| `GET v1/Apparatus/exercise/{id}` | the exercise schedule | 6 h (**day 1**: bearer access) |

A 403 or 404 on an optional route turns it off for 24 h. Never sent:
`GET v1/Apparatus/exerciseNow/{id}` (starts the engine), and the schedule
write `PUT v1/Apparatus/exercise/{id}` with `{interval, day, timeUtc}` (a
later control, with its own plan).

## Fields

- `apparatusStatus`: 0 Unknown, 1 Ready, 2 Running, 3 Exercising, 4 Warning,
  5 Fault, 6 Communication issue, 7 Disconnected, 8 Switched off.
- Properties by `type`: 70 battery V, 71 run hours, 32 protection hours,
  88 fuel type, 95 exercise minutes (**day 1**: meaning).
- `lastSeen`: the generator's own cloud check-in, about once a day, plus the
  start and end of each event.
- `isConnected`, `showWarning`, `hasMaintenanceAlert`, `alarmEcodeLabel`
  (the warning or fault name).
- Schedule: `scheduleIsSet`, `interval` (0 weekly, 1 bi-weekly, 2 monthly),
  `day` (0–6 Sunday–Saturday for weekly), `timeUtc` (`HH:mm[:ss]`). **Despite its
  name, `timeUtc` is wall time on the generator's controller (site time), not UTC**
  (verified live 2026-12-09: the Sun Peaks unit reads `12:02`, and its status
  history shows every exercise since Nov 1 starting 19:01–19:02 UTC, i.e. 12:02 MST).
  The connector places each occurrence on its site-local date with zoneinfo, so a
  zone with daylight saving keeps the same wall time all year. What the controller does
  with a time that doesn't exist (clocks forward) or happens twice (clocks back) is not
  known: the connector gives the first no verdict and watches both instants of the
  second. The Mobile Link web
  app shows it with `moment.utc(...).format("hh:mm A")`, which prints it unchanged.
- Utility loss: the bundle defines a status map with `RunningUtilityLoss: 400`,
  but no route is known to carry it. Until one does, `utility_lost` is null and
  the connector never claims an outage (**day 1**: look for it).

## Sun Peaks observations (no identifiers)

- Weekly exercise Sundays 12:02 PM MST on the controller (`timeUtc` "12:02"), which is
  19:02 UTC; history shows starts at 19:01–19:02 UTC, about 13 min. (Earlier notes said
  19:04 UTC: that was Home Assistant's polling, not the start.)
- Battery: 12.6–12.8 V resting, 13.6–14.7 V on charge after a run, 10.4 V
  once at crank. Hence the 12.2 V default and the "two distinct reports while
  Ready, an hour after a run" rule. (The 12.6–12.8 V resting figure is the
  standard for a 12 V lead-acid battery, not a measurement here.)
- Model: the details response carries `serialNumber` but no `modelNumber`; the
  apparatus list has it (Home Assistant's model sensor reads the list). The
  connector takes the details' model when present, else the listed one.
- Name: Mobile Link's generator name is the site's, so the connector never uses
  it alone as the appliance name (ux-copy §0).
