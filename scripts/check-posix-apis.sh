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
    if [ -z "$added" ]; then
        continue
    fi

    # Use Python AST to verify each flagged line is inside an os.name guard block
    if ! git show ":$file" | python3 -c '
import ast
import sys

POSIX_APIS = [
    "signal.SIGKILL", "os.killpg", "os.getpgid",
    "select.POLLHUP", "select.POLLERR", "select.poll()",
    "pty.", "fcntl.", "termios.", ".prctl(", "PR_SET_PDEATHSIG",
]

source = sys.stdin.read()
try:
    tree = ast.parse(source)
except SyntaxError:
    sys.exit(0)  # Skip files that do not parse

lines = source.splitlines()

# Collect line ranges covered by os.name guard blocks
guarded_ranges = []

def is_os_name_test(node):
    """Check if a test expression involves os.name comparison."""
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and child.attr == "name":
            if isinstance(child.value, ast.Name) and child.value.id == "os":
                return True
    return False

def collect_guarded(node):
    """Recursively collect line ranges inside os.name guard blocks."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.If) and is_os_name_test(child.test):
            # The body and orelse of this If are guarded
            for stmt in child.body:
                guarded_ranges.append((stmt.lineno, stmt.end_lineno or stmt.lineno))
            for stmt in child.orelse:
                guarded_ranges.append((stmt.lineno, stmt.end_lineno or stmt.lineno))
        collect_guarded(child)

collect_guarded(tree)

# Find lines with POSIX APIs that are NOT inside any guarded range
violations = []
for lineno, line in enumerate(lines, start=1):
    for api in POSIX_APIS:
        if api in line:
            # Check if this line is inside a guarded range
            inside = any(start <= lineno <= end for start, end in guarded_ranges)
            if not inside:
                # Also check if the line itself is an os.name guard condition
                stripped = line.strip()
                if "os.name" not in stripped:
                    violations.append((lineno, line.rstrip()))
            break

if violations:
    for lineno, line in violations:
        print(f"  line {lineno}: {line}")
    sys.exit(1)
sys.exit(0)
' 2>/dev/null; then
        echo "ERROR: $file adds POSIX-only APIs outside os.name guard blocks:"
        git show ":$file" | python3 -c '
import ast
import sys

POSIX_APIS = [
    "signal.SIGKILL", "os.killpg", "os.getpgid",
    "select.POLLHUP", "select.POLLERR", "select.poll()",
    "pty.", "fcntl.", "termios.", ".prctl(", "PR_SET_PDEATHSIG",
]

source = sys.stdin.read()
try:
    tree = ast.parse(source)
except SyntaxError:
    sys.exit(0)

lines = source.splitlines()
guarded_ranges = []

def is_os_name_test(node):
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and child.attr == "name":
            if isinstance(child.value, ast.Name) and child.value.id == "os":
                return True
    return False

def collect_guarded(node):
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.If) and is_os_name_test(child.test):
            for stmt in child.body:
                guarded_ranges.append((stmt.lineno, stmt.end_lineno or stmt.lineno))
            for stmt in child.orelse:
                guarded_ranges.append((stmt.lineno, stmt.end_lineno or stmt.lineno))
        collect_guarded(child)

collect_guarded(tree)

for lineno, line in enumerate(lines, start=1):
    for api in POSIX_APIS:
        if api in line:
            inside = any(start <= lineno <= end for start, end in guarded_ranges)
            if not inside:
                stripped = line.strip()
                if "os.name" not in stripped:
                    print(f"  line {lineno}: {line.rstrip()}")
            break
' 2>/dev/null
        echo ""
        echo "POSIX-only APIs must be inside 'os.name == \"nt\"' / 'os.name != \"nt\"' guards."
        echo "Do not use getattr/cast fallbacks. See src/sattlint/application/cancellation.py for the pattern."
        failed=1
    fi
done

if [ "$failed" -eq 1 ]; then
    exit 1
fi
exit 0
