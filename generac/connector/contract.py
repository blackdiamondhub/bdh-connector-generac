"""``generac.generator/1``: Generac's extra readings on top of the hub's ``generator/1``.

Sensors only (no controls), so the hub admits it without an approval. A
future exercise-schedule control lands here in its own version (plan §2.2).
"""

from bdh_sdk import Setting
from bdh_sdk.appliance_contracts import NUM, STR, Extension, SensorDef
from bdh_sdk.plugins import BOOL, CHOICE, SECRET, TEXT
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
                 "Checked only while the generator is on standby. With utility power on, the charger keeps a healthy "
                 "battery at about 13–14.7 V; with the charger off it reads about 12.6–12.8 V.")
LOW_BATTERY_CHOICES = (("11.8", "11.8 V"), ("12.0", "12.0 V"), ("12.2", "12.2 V"), ("12.4", "12.4 V"))
S_NOT_HEARD = ("Alert if it hasn't checked in for", "It normally checks in once a day.")
NOT_HEARD_CHOICES = (("36", "36 hours"), ("48", "48 hours"), ("72", "72 hours"))
S_CONFIRM_EXERCISE = ("Confirm each exercise",
                      "Sends a quiet phone notification a few minutes after each exercise that finishes normally. "
                      "Problems are always sent, whatever this says. Needs Settings → Phone notifications.")
S_CONFIRM_POWER_OUT = ("Notify when the generator starts",
                       "Sends a quiet phone notification when the generator starts outside its exercise time. Mobile "
                       "Link doesn't say whether the power is out, so the notification doesn't either.")
S_CONFIRM_POWER_BACK = ("Notify when the generator stops after running",
                        "Sends a quiet phone notification when the generator stops after running outside its "
                        "exercise time, saying how long it ran. Problems are always sent, whatever this says.")
S_EXERCISE_MODE = ("If Mobile Link has no exercise schedule",
                   "The hub uses Mobile Link's exercise schedule whenever it can read it. If it can't, the hub can "
                   "use the day and time below, once you've checked them on the generator's controller, or not "
                   "check exercises.")
EXERCISE_MODE_CHOICES = (("unavailable", "Don't check exercises"), ("configured", "Use the day and time below"))
S_EXERCISE_SCHEDULE = ("Exercise day and time",
                       "Only used when Mobile Link has no schedule. Enter it as the generator's controller shows it, "
                       "in lodge time, e.g. \"Sun 12:02 PM\".")
EXERCISE_SCHEDULE_PLACEHOLDER = "Sun 12:02 PM"
EXERCISE_SCHEDULE_ERROR = "Use a day and a time, like Sun 12:02 PM."
S_VENDOR = ("Data source",
            "Mobile Link for the real generator. Sample data shows a made-up generator, for trying the hub without "
            "one; don't use it at the lodge.")
VENDOR_CHOICES = (("mobilelink", "Mobile Link"), ("sample", "Sample data (not a real generator)"))

#: Defaults (lead, pending Stefan where noted in the plan): 12.2 V, 48 h, notes on, exercise mode (b).
DEFAULTS = {"email": "", "low_battery_v": "12.2", "not_heard_h": "48", "confirm_exercise": True,
            "confirm_power_out": True, "confirm_power_back": True, "exercise_mode": "unavailable",
            "exercise_schedule": "", "vendor": "mobilelink"}


def _s(key, copy, type, **kw):
    return Setting(key, copy[0], type, help=copy[1], **kw)


# The exercise day and time is lodge-local text ("Sun 12:02 PM" or "Sun 12:02"), read by exercise.parse_local;
# each occurrence becomes UTC on its own date. The hub builds a container app's settings from its manifest, so a
# parse() override here would never run at save time: there is no app-side validation hook in this SDK. An
# unreadable value means exercises aren't checked (logged once), and EXERCISE_SCHEDULE_ERROR waits for that hook.
SETTINGS = (
    _s("email", S_EMAIL, TEXT_SETTING, default=DEFAULTS["email"]),
    _s("password", S_PASSWORD, SECRET),
    _s("low_battery_v", S_LOW_BATTERY, CHOICE, default=DEFAULTS["low_battery_v"], choices=LOW_BATTERY_CHOICES),
    _s("not_heard_h", S_NOT_HEARD, CHOICE, default=DEFAULTS["not_heard_h"], choices=NOT_HEARD_CHOICES),
    _s("confirm_exercise", S_CONFIRM_EXERCISE, BOOL, default=DEFAULTS["confirm_exercise"]),
    _s("confirm_power_out", S_CONFIRM_POWER_OUT, BOOL, default=DEFAULTS["confirm_power_out"]),
    _s("confirm_power_back", S_CONFIRM_POWER_BACK, BOOL, default=DEFAULTS["confirm_power_back"]),
    _s("exercise_mode", S_EXERCISE_MODE, CHOICE, default=DEFAULTS["exercise_mode"], choices=EXERCISE_MODE_CHOICES),
    _s("exercise_schedule", S_EXERCISE_SCHEDULE, TEXT, default=DEFAULTS["exercise_schedule"],
       max_length=24, placeholder=EXERCISE_SCHEDULE_PLACEHOLDER),
    _s("vendor", S_VENDOR, CHOICE, default=DEFAULTS["vendor"], choices=VENDOR_CHOICES),
)