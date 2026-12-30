#!/bin/sh
# Script to create git tags. Requires explicit authorization.
# Usage: scripts/git-tag.sh <tag-name>
# This script always fails. Tags must be created manually by the user
# after explicit authorization in the current session.

echo "ERROR: Tag creation is restricted."
# Tag creation triggers CI/CD publishes (PyPI, GitHub releases).
echo "Tags must only be created by the user after explicit authorization."
echo "If you have been authorized, run: git tag -a <tag> -m <message>"
exit 1
