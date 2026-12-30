#!/bin/sh
# Pre-commit hook: Detect POSIX-only APIs used outside os.name guards.
#
# POSIX-only APIs (signal.SIGKILL, os.killpg, select.POLLHUP, select.poll,
# pty.*, fcntl.*, termios.*, prctl) must be inside `os.name` guards so
# pyright can narrow types correctly on Windows. Using getattr/cast
# fallbacks instead of os.name guards is prohibited.
#
# Files matching *_posix.py or *_linux.py are exempt (they are platform-
# specific by name and excluded from Windows collection via conftest.py).

set -e

POSIX_APIS='signal\.SIGKILL|os\.killpg|os\.getpgid|select\.POLLHUP|select\.POLLERR|select\.poll\(\)|pty\.|fcntl\.|termios\.|\.prctl\(|PR_SET_PDEATHSIG'

failed=0

for file in $(git diff --cached --name-only --diff-filter=ACM | grep '\.py$'); do
    # Skip platform-specific files
    case "$file" in
        *_posix.py|*_linux.py|*_darwin.py) continue ;;
    esac

    # Check if the file adds POSIX-only APIs
    added=$(git diff --cached -U0 "$file" | grep '^+' | grep -v '^+++' | grep -E "$POSIX_APIS" || true)
    if [ -n "$added" ]; then
        # Check if the additions are inside os.name guards
        # Simple heuristic: if the file contains "os.name" near the API usage,
        # it's probably guarded. Otherwise flag it.
        if ! grep -q 'os\.name' "$file"; then
            echo "ERROR: $file adds POSIX-only APIs without os.name guards:"
            echo "$added"
            echo ""
            echo "POSIX-only APIs must be inside 'os.name == \"nt\"' / 'os.name != \"nt\"' guards."
            echo "Do not use getattr/cast fallbacks. See src/sattlint/application/cancellation.py for the pattern."
            failed=1
        fi
    fi
done

if [ "$failed" -eq 1 ]; then
    exit 1
fi
exit 0
