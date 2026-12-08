"""``generac.generator/1``: Generac's extra readings on top of the hub's ``generator/1``.

Sensors only (no controls), so the hub admits it without an approval. A
future exercise-schedule control lands here in its own version (plan §2.2).
"""

from bdh_sdk import Setting
from bdh_sdk.appliance_contracts import NUM, STR, Extension, SensorDef
from bdh_sdk.plugins import BOOL, CHOICE, SECRET
from bdh_sdk.plugins import STR as TEXT_SETTING

BASE = "generator/1"
ID = "generac.generator/1"

GENERAC_GENERATOR = Extension(ID, "Generac generator", extends=BASE, owner="generac", sensors={
    "generac_protection_hours": SensorDef(NUM, "h"),
    "generac_status_text": SensorDef(STR),
    "generac_alarm_label": SensorDef(STR),
    "generac_exercise_set_minutes": SensorDef(NUM, "min"),
    "generac_link": SensorDef(STR),
    "generac_subscription": SensorDef(STR),
})

# -- D. settings (ux-copy D; copy.py re-exports these) ----------------------------------------------------------------------------------

S_EMAIL = ("Mobile Link email",
           "The email you sign in to the Mobile Link app with. The hub signs in to Mobile Link over the internet and "
           "only reads the generator's status: it can't start, stop or change it.")
S_PASSWORD = ("Mobile Link password",
              "Kept encrypted on the hub and never shown again. The hub uses it to sign in again by itself about "
              "every 3 months. After saving, the generator appears in Settings → Connectors within a few minutes. "
              "If sign-in fails, you get a phone notification saying why.")
S_LOW_BATTERY = ("Starting battery low below",
                 "Checked only while the generator is on standby. A healthy battery reads about 12.6–12.8 V at rest, "
                 "higher while charging after a run.")
LOW_BATTERY_CHOICES = (("11.8", "11.8 V"), ("12.0", "12.0 V"), ("12.2", "12.2 V"), ("12.4", "12.4 V"))
S_NOT_HEARD = ("Alert if it hasn't checked in for", "It normally checks in once a day.")
NOT_HEARD_CHOICES = (("36", "36 hours"), ("48", "48 hours"), ("72", "72 hours"))
S_CONFIRM_EXERCISE = ("Confirm each exercise",
                      "Sends a quiet phone notification a few minutes after each exercise that finishes normally. "
                      "Problems are always sent, whatever this says. Needs Settings → Phone notifications.")
S_CONFIRM_POWER_OUT = ("Notify when the generator starts",
                       "Sends a quiet phone notification when the generator starts outside its exercise time, saying "
                       "\"Power is out\" when Mobile Link confirms an outage. If the power is out and the generator "
                       "isn't running, you always get an urgent alert, whatever this says.")
S_CONFIRM_POWER_BACK = ("Notify when the generator stops after running",
                        "Sends a quiet phone notification when the generator stops after running outside its "
                        "exercise time, saying how long it ran, and \"Power back on\" when Mobile Link confirms the "
                        "power came back. Problems are always sent, whatever this says.")
# Engineer copy, pending bdh-ux (staff settings for plan §4.5 and the sample backend).
S_EXERCISE_MODE = ("If Mobile Link won't share the exercise schedule",
                   "Mobile Link's own schedule is always used when the hub can read it. Otherwise the hub can use "
                   "the schedule below, once you've checked it against the generator's controller, or not check "
                   "exercises at all.")
EXERCISE_MODE_CHOICES = (("unavailable", "Don't check exercises"), ("configured", "Use the schedule below"))
S_EXERCISE_SCHEDULE = ("Exercise schedule (UTC)",
                       "Only used when Mobile Link won't share it. Weekly, as day and UTC time, e.g. \"Sun 19:04\".")
S_VENDOR = ("Data source", "Mobile Link for the real generator, or sample data to try the hub without one.")
VENDOR_CHOICES = (("mobilelink", "Mobile Link"), ("sample", "Sample data"))



#: Defaults (lead, pending Stefan where noted in the plan): 12.2 V, 48 h, notes on, exercise mode (b).
DEFAULTS = {"email": "", "low_battery_v": "12.2", "not_heard_h": "48", "confirm_exercise": True,
            "confirm_power_out": True, "confirm_power_back": True, "exercise_mode": "unavailable",
            "exercise_schedule": "", "vendor": "mobilelink"}


def _s(key, copy, type, **kw):
    return Setting(key, copy[0], type, help=copy[1], **kw)


SETTINGS = (
    _s("email", S_EMAIL, TEXT_SETTING, default=DEFAULTS["email"]),
    _s("password", S_PASSWORD, SECRET),
    _s("low_battery_v", S_LOW_BATTERY, CHOICE, default=DEFAULTS["low_battery_v"], choices=LOW_BATTERY_CHOICES),
    _s("not_heard_h", S_NOT_HEARD, CHOICE, default=DEFAULTS["not_heard_h"], choices=NOT_HEARD_CHOICES),
    _s("confirm_exercise", S_CONFIRM_EXERCISE, BOOL, default=DEFAULTS["confirm_exercise"]),
    _s("confirm_power_out", S_CONFIRM_POWER_OUT, BOOL, default=DEFAULTS["confirm_power_out"]),
    _s("confirm_power_back", S_CONFIRM_POWER_BACK, BOOL, default=DEFAULTS["confirm_power_back"]),
    _s("exercise_mode", S_EXERCISE_MODE, CHOICE, default=DEFAULTS["exercise_mode"], choices=EXERCISE_MODE_CHOICES),
    _s("exercise_schedule", S_EXERCISE_SCHEDULE, TEXT_SETTING, default=DEFAULTS["exercise_schedule"]),
    _s("vendor", S_VENDOR, CHOICE, default=DEFAULTS["vendor"], choices=VENDOR_CHOICES),
)