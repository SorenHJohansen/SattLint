#!/bin/sh
# Install git hooks from scripts/hooks/ into .git/hooks/.
# Run this after cloning the repository.

set -e

REPO_ROOT="$(git rev-parse --show-toplevel)"
HOOKS_DIR="$REPO_ROOT/.git/hooks"
SCRIPTS_DIR="$REPO_ROOT/scripts/hooks"

echo "Installing git hooks..."

for hook in commit-msg pre-push; do
    if [ -f "$SCRIPTS_DIR/$hook" ]; then
        cp "$SCRIPTS_DIR/$hook" "$HOOKS_DIR/$hook"
        chmod +x "$HOOKS_DIR/$hook"
        echo "  Installed: $hook"
    fi
done

echo "Done. Hooks installed from $SCRIPTS_DIR"
