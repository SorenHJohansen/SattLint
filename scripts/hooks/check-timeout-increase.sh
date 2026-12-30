#!/bin/sh
# Pre-commit hook: Detect test timeout increases.
# Increasing timeouts papers over performance problems. Root cause
# must be investigated instead.

set -e

failed=0

for file in $(git diff --cached --name-only --diff-filter=ACM | grep '\.py$'); do
    # Look for added lines that increase timeout values
    added=$(git diff --cached -U0 "$file" | grep '^+' | grep -v '^+++' | grep -iE 'timeout.*=[[:space:]]*[0-9]+' || true)
    if [ -n "$added" ]; then
        # Check if it's a decrease (allowed) or increase (blocked)
        # Simple heuristic: flag any added timeout line for review
        echo "WARNING: $file adds timeout configuration:"
        echo "$added"
        echo ""
        echo "Timeout increases are prohibited. Investigate the root cause of slow tests."
        echo "If this is intentional, add '# noqa: timeout-increase' to the line."
        failed=1
    fi
done

if [ "$failed" -eq 1 ]; then
    exit 1
fi
exit 0
