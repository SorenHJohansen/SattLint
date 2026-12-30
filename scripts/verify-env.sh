#!/bin/sh
# Verify the Python environment resolves internal packages from the expected source.
# Run before benchmarks or cross-repository work.
# Usage: scripts/verify-env.sh [expected_src_path]

set -e

EXPECTED="${1:-$(pwd)/src}"

echo "Checking sattlint resolution..."
ACTUAL=$(python -c "import sattlint; print(sattlint.__file__)" 2>/dev/null || echo "NOT_FOUND")

case "$ACTUAL" in
    "$EXPECTED"*)
        echo "OK: sattlint resolves from $ACTUAL"
        ;;
    "NOT_FOUND")
        echo "ERROR: sattlint is not importable"
        exit 1
        ;;
    *)
        echo "ERROR: sattlint resolves from $ACTUAL"
        echo "Expected: $EXPECTED"
        echo "Run 'just link' or fix your PYTHONPATH/venv."
        exit 1
        ;;
esac

echo "Checking sattline_parser resolution..."
PARSER_ACTUAL=$(python -c "import sattline_parser; print(sattline_parser.__file__)" 2>/dev/null || echo "NOT_FOUND")
if [ "$PARSER_ACTUAL" = "NOT_FOUND" ]; then
    echo "WARNING: sattline_parser is not importable (may be optional)"
else
    echo "OK: sattline_parser resolves from $PARSER_ACTUAL"
fi

echo "Environment check passed."
