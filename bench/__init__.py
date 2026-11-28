"""Deterministic performance benchmark harness for SattLint.

The harness is opt in and never collected by the pytest suite. Run it with
``python -m bench.run_benchmark``; the generated projects and caches live in a
temporary directory and are removed after a passing run.
"""
