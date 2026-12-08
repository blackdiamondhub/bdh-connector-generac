"""The Generac connector: Mobile Link in, ``generator/1`` reports, signals and phone notes out.

Only ``client.py`` talks to Generac. ``execute`` refuses every command: the
generator is monitor-only, and ``exerciseNow`` is never sendable.
"""
