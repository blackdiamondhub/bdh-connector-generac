# knowledge/

Vendor notes for the Generac connector. Nothing here is live data: the
generator in the fixtures is synthetic (apparatus 100001, `TEST-MODEL-1`),
and `tests/test_guard.py` fails if a known live identifier, a real email
address or a token ever appears in the package.

- `vendor-notes.md`: the Mobile Link routes, fields and status codes the
  connector relies on, and what is still to confirm on day 1.
- `manual-refs.md`: the owner's manual pages behind each how-to (a release gate).
- `THIRD_PARTY.md`: where the client's sign-in flow comes from, and its licence.
- `fixtures/`: sanitised Mobile Link answers the fake cloud serves
  (`connector/fake.py`), for the tests and the `sample` data source.
- `replay/`: what the connector sends the hub in three scenarios (an exercise,
  a fault, a lost connection), with times relative to the start. Produced by
  `python -m generac.tests.replay --write`; `tests/test_replay.py` keeps them
  current. The hub's tests can replay them on their own clock.
