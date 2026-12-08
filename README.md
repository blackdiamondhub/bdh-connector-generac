# bdh-connector-generac

A BlackDiamondHub connector for a **Generac standby generator**, read from the
Generac **Mobile Link** cloud. App id `generac`, headless, no pages.

It is **monitor-only**: it reports the generator as a `generator/1` appliance
(with the `generac.generator/1` extension) and raises the hub's alerts, but it
can't start, stop or change the generator. `execute` refuses every command and
the HTTP client refuses any request that isn't one of four reviewed GETs.

## What it reports

- State: ready, running, exercising, warning, fault, switched off, offline.
- Battery voltage, run hours, protection hours, last check-in, the weekly
  exercise result and the next exercise.
- Signals (the hub turns them into alerts): fault, switched off and
  battery/charger warnings are **urgent** (after two reads in a row); other
  warnings, low battery, a missed or failed exercise and a lost connection
  (after 6 h) are problems; maintenance due is a maintenance note.
- Quiet phone notes: "Generator exercise OK" after each weekly exercise, and
  "Generator is running" / "Generator stopped" for runs outside the exercise.

## Settings

Settings → Apps → Generac: the Mobile Link email and password (kept in the hub
vault; the connector signs in itself and keeps its own session), the
notification switches, the low-battery and not-heard thresholds, and how the
exercise is checked (the Mobile Link schedule, a fixed weekly time, or not at
all).

## Development

```sh
pip install -e . bdh-sdk  # the SDK wheel from its GitHub release
python -m unittest discover -s generac/tests -t .
python -m bdh_sdk.lint
python -m generac.tests.replay --write   # after a deliberate change to what is sent
```

The tests run the real client, sign-in state machine, DPoP proofs and parsers
against `connector/fake.py` (a fake Mobile Link and Auth0) on a fake clock.
Nothing in the tests touches the network.

See `generac/connector/knowledge/` for the vendor notes and the third-party
licence.
