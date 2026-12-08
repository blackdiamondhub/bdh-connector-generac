"""``execute(appliance, cmd)``: the generator has no controls, so every command is refused.

Monitor-only by design (plan §2): nothing here reads or writes the vendor.
``exerciseNow`` is blocked in the transport as well; a future
exercise-schedule control will come in its own version with its own plan.
"""

from bdh_sdk import appliances as ap


def execute(appliance, cmd):
    return ap.Refused("invalid_value", "This generator is monitor-only: the hub can't control it.")
