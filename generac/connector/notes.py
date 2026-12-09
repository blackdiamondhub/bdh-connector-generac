"""Phone notes (plan §3.4): a small persisted outbox with the cut-offs re-checked at every attempt.

A note is queued once per stable key, retried each pass until ``notify.phone``
returns True, and dropped (logged once) when any cut-off fails at send time:

- the event it reports happened before this epoch's first good read;
- more than 6 h have passed since it (the run's end, or its start for a start note);
- its ``confirm_*`` setting is now off;
- it was queued under an older credential epoch.

The sign-in note has no time cut-off; it is fenced by its epoch only.
"""

import logging

from bdh_sdk import notify

log = logging.getLogger(__name__)

CUTOFF_S = 6 * 3600
MAX_OUTBOX = 50
KEEP_SENT = 200


class Outbox:
    def __init__(self, state, send=None):
        self.s = state
        self.s.setdefault("outbox", [])
        self.s.setdefault("sent", {})
        self.send = send or notify.phone

    def queue(self, key, title, body, *, at, epoch, setting=None, priority="low", cutoff=True):
        """Queue a note about something that happened at ``at`` (epoch seconds). False if already handled."""
        if key in self.s["sent"] or any(n["key"] == key for n in self.s["outbox"]):
            return False
        self.s["outbox"].append({"key": key, "title": title, "body": body, "at": at, "epoch": epoch,
                                 "setting": setting, "priority": priority, "cutoff": cutoff})
        if len(self.s["outbox"]) > MAX_OUTBOX:
            dropped = self.s["outbox"].pop(0)
            log.warning("phone note dropped: the outbox is full (%s)", dropped["key"].split(":")[0])
        return True

    def _why_not(self, n, now, epoch, first_good, enabled):
        if n["epoch"] != epoch:
            return "the account changed"
        if n["setting"] and not enabled(n["setting"]):
            return "turned off"
        if n["cutoff"]:
            if first_good is None or n["at"] < first_good:
                return "before the first reading"
            if now - n["at"] > CUTOFF_S:
                return "too late"
        return None

    def flush(self, now, *, epoch, first_good, enabled, hold=None):
        """Try every queued note; returns how many the hub took. ``hold(key)`` True keeps a note queued untouched."""
        sent = 0
        keep = []
        for n in self.s["outbox"]:
            if hold is not None and hold(n["key"]):
                keep.append(n)
                continue
            why = self._why_not(n, now, epoch, first_good, enabled)
            if why:
                log.info("phone note %s not sent: %s", n["key"].split(":")[0], why)
                self.s["sent"][n["key"]] = now
                continue
            try:
                ok = self.send(n["title"], n["body"], key=n["key"], priority=n["priority"], app="generac")
            except Exception as exc:  # noqa: BLE001 - a bad note must not stop the others
                log.warning("phone note %s failed: %s", n["key"].split(":")[0], type(exc).__name__)
                ok = False
            if ok:
                self.s["sent"][n["key"]] = now
                sent += 1
            else:
                keep.append(n)
        self.s["outbox"] = keep
        if len(self.s["sent"]) > KEEP_SENT:
            for key in sorted(self.s["sent"], key=self.s["sent"].get)[:len(self.s["sent"]) - KEEP_SENT]:
                del self.s["sent"][key]
        return sent

    def fence(self, epoch):
        """Drop notes queued under another epoch (a credential change)."""
        before = len(self.s["outbox"])
        self.s["outbox"] = [n for n in self.s["outbox"] if n["epoch"] == epoch]
        return before - len(self.s["outbox"])

    def drop(self, key):
        """Drop a queued note that no longer makes sense (a start note once its run has ended)."""
        before = len(self.s["outbox"])
        self.s["outbox"] = [n for n in self.s["outbox"] if n["key"] != key]
        if len(self.s["outbox"]) != before:
            log.info("phone note %s dropped: overtaken", key.split(":")[0])
        return before - len(self.s["outbox"])

    def clear(self):
        """Drop every queued note (the generator's binding was reset)."""
        n = len(self.s["outbox"])
        self.s["outbox"] = []
        return n
