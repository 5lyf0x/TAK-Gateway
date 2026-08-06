# Replay Enrollment Compatibility

Starting with TAK Gateway i158, **Configure Replay Enrollment** is named **Configure TAK Map Enrollment**. Replay remains supported, but it is now one capability of the durable `tak-map-service` identity.

See `TAK-MAP-ENROLLMENT.md` for the current setup, migration, direct-basemap, and future-service model. The legacy `/replay-enrollment-configure` POST path and `tak_replay_enrollment.py` entry point remain as compatibility wrappers.
