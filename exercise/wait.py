"""Alias entry point for the water-level wait drill.

Canonical implementation: ``python -m exercise.wait_drill``.
This module keeps the short ``exercise.wait`` invocation working as well.
"""

from exercise.wait_drill import main

if __name__ == '__main__':
    raise SystemExit(main())
