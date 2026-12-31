#!/bin/sh
# Pre-commit hook: Detect test timeout increases.
# Increasing timeouts papers over performance problems. Root cause
# must be investigated instead. Decreases and new timeouts are allowed.
# Use '# noqa: timeout-increase' on the line to allow an intentional increase.

set -e

failed=0

for file in $(git diff --cached --name-only --diff-filter=ACM | grep '\.py$'); do
    result=$(git diff --cached -U0 "$file" | awk '
        /^@@/ {
            # New hunk: check the previous one
            if (in_hunk && new_count > 0) {
                max_old = 0
                for (i = 1; i <= old_count; i++) {
                    if (old_vals[i] > max_old) max_old = old_vals[i]
                }
                for (i = 1; i <= new_count; i++) {
                    if (old_count > 0 && new_vals[i] > max_old) {
                        printf "ERROR: %s increases timeout from %d to %d:\n  %s\n\n", FILENAME, max_old, new_vals[i], new_lines[i]
                        printf "Timeout increases are prohibited. Investigate the root cause of slow tests.\n"
                        printf "If this is intentional, add \x27# noqa: timeout-increase\x27 to the line.\n"
                        found = 1
                    }
                }
            }
            delete old_vals; delete new_vals; delete new_lines
            old_count = 0; new_count = 0; in_hunk = 1
            next
        }
        /^-/{ # Removed line
            line = $0
            while (match(line, /timeout["'"'"']?[[:space:]]*[:=][[:space:]]*[0-9]+(\.[0-9]+)?/)) {
                val = substr(line, RSTART, RLENGTH)
                gsub(/.*[:=][[:space:]]*/, "", val)
                old_count++
                old_vals[old_count] = int(val)
                line = substr(line, RSTART + RLENGTH)
            }
            next
        }
        /^\+\+\+/{ next } # Skip file header
        /^\+/{ # Added line
            if ($0 ~ /#[[:space:]]*noqa[:][[:space:]]*timeout-increase/) next
            line = $0
            while (match(line, /timeout["'"'"']?[[:space:]]*[:=][[:space:]]*[0-9]+(\.[0-9]+)?/)) {
                val = substr(line, RSTART, RLENGTH)
                gsub(/.*[:=][[:space:]]*/, "", val)
                new_count++
                new_vals[new_count] = int(val)
                new_lines[new_count] = $0
                line = substr(line, RSTART + RLENGTH)
            }
            next
        }
        END {
            # Process the last hunk
            if (in_hunk && new_count > 0) {
                max_old = 0
                for (i = 1; i <= old_count; i++) {
                    if (old_vals[i] > max_old) max_old = old_vals[i]
                }
                for (i = 1; i <= new_count; i++) {
                    if (old_count > 0 && new_vals[i] > max_old) {
                        printf "ERROR: %s increases timeout from %d to %d:\n  %s\n\n", FILENAME, max_old, new_vals[i], new_lines[i]
                        printf "Timeout increases are prohibited. Investigate the root cause of slow tests.\n"
                        printf "If this is intentional, add \x27# noqa: timeout-increase\x27 to the line.\n"
                        found = 1
                    }
                }
            }
            if (found) exit 1
        }
    ' 2>&1)

    if [ -n "$result" ]; then
        echo "$result"
        failed=1
    fi
done

if [ "$failed" -eq 1 ]; then
    exit 1
fi
exit 0
