#!/usr/bin/env python3
"""Compatibility entry point for the renamed TAK Map enrollment workflow."""
from tak_map_enrollment import main

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        import json, sys
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        raise SystemExit(1)
