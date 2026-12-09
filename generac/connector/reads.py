"""A details read as ``generator/1`` + ``generac.generator/1`` values (plan §3.5 state map).

Every report carries every field, with an explicit None for what the read
didn't say: the hub never keeps a stale value as current. ``utility_lost`` is
None until Mobile Link gives vendor evidence of an outage (it doesn't today).
"""

STATE = {0: "unknown", 1: "ready", 2: "running", 3: "exercising", 4: "warning", 5: "fault",
         6: "offline", 7: "offline", 8: "off"}


def state_of(status):
    return STATE.get(status, "unknown")


def online_of(d):
    if d.is_connected is None and d.status is None:
        return None
    return bool(d.is_connected) and d.status not in (6, 7)


def running_of(status):
    if status in (2, 3):
        return True
    if status in (None, 0, 6, 7):
        return None
    return False


def fault_codes(d):
    if d.status in (4, 5) and d.alarm_label:
        return [d.alarm_label[:60]]
    return [] if d.status is not None else None


def values(d, exercise=None, utility_lost=None):
    """The report for details ``d``; None when ``online`` and ``state`` can't be filled."""
    online = online_of(d)
    if online is None:
        return None
    out = {
        "online": online,
        "state": state_of(d.status),
        "running": running_of(d.status),
        "utility_lost": utility_lost,
        "battery_v": d.battery_v,
        "run_hours": d.run_hours,
        "last_seen_at": d.last_seen,
        "exercise_due_at": None,
        "exercise_result": None,
        "exercise_started_at": None,
        "exercise_minutes": None,
        "next_exercise_at": None,
        "maintenance_due": d.maintenance,
        "fault_codes": fault_codes(d),
        "generac_protection_hours": d.protection_hours,
        "generac_status_text": d.status_text,
        "generac_alarm_label": d.alarm_label,
        "generac_exercise_set_minutes": d.exercise_set_minutes,
        "generac_link": d.link,
        "generac_subscription": d.subscription,
    }
    if exercise:
        out.update(exercise)
    return out


def identity(d, listed_model=None):
    """What the device says it is. Mobile Link's details often leave ``modelNumber`` out; the apparatus list
    carries it, so the listed model fills in."""
    return {"brand": "Generac", "model": d.model or listed_model, "serial": d.serial}
