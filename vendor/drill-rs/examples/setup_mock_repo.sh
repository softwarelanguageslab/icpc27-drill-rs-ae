#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="${1:-/tmp/drill-rs-mock-repo}"

rm -rf "$REPO_DIR"
mkdir -p "$REPO_DIR"
cd "$REPO_DIR"

git init -b main -q
git config user.name "Mock Author"
git config user.email "mock@example.com"

# Commit 1: initial project files
mkdir -p src
cat <<'EOF' > README.md
# Mock Project

A small sample repository for trying out drill-rs examples.
EOF

cat <<'EOF' > src/main.py
def greet(name: str) -> str:
    return f"Hello, {name}!"

if __name__ == "__main__":
    print(greet("world"))
EOF

git add README.md src/main.py
GIT_AUTHOR_DATE="2026-01-01T10:00:00Z" GIT_COMMITTER_DATE="2026-01-01T10:00:00Z" \
    git commit -q -m "feat: initial project setup"

# Commit 2: add utility module
cat <<'EOF' > src/utils.py
def add(a: int, b: int) -> int:
    return a + b

def subtract(a: int, b: int) -> int:
    return a - b
EOF

git add src/utils.py
GIT_AUTHOR_DATE="2026-01-02T11:30:00Z" GIT_COMMITTER_DATE="2026-01-02T11:30:00Z" \
    git commit -q -m "feat: add arithmetic helpers"

# Commit 3: fix edge case and update README
cat <<'EOF' > src/main.py
from utils import add

def greet(name: str) -> str:
    cleaned = name.strip() or "world"
    return f"Hello, {cleaned}!"

if __name__ == "__main__":
    print(greet("drill-rs"))
    print("2 + 3 =", add(2, 3))
EOF

cat <<'EOF' >> README.md

## Usage
Run `python src/main.py`.
EOF

git add src/main.py README.md
GIT_AUTHOR_DATE="2026-01-03T14:15:00Z" GIT_COMMITTER_DATE="2026-01-03T14:15:00Z" \
    git commit -q -m "fix: handle empty name in greet and document usage"

# Commit 4: rename and slightly modify utils.py (demonstrates track_renames)
git mv src/utils.py src/math_helpers.py
cat <<'EOF' >> src/math_helpers.py

def multiply(a: int, b: int) -> int:
    return a * b
EOF

git add src/math_helpers.py
GIT_AUTHOR_DATE="2026-01-04T09:45:00Z" GIT_COMMITTER_DATE="2026-01-04T09:45:00Z" \
    git commit -q -m "refactor: rename utils.py to math_helpers.py and add multiply"

# Commit 5: docs update
cat <<'EOF' >> README.md
Requires Python 3.8+.
EOF

git add README.md
GIT_AUTHOR_DATE="2026-01-05T16:00:00Z" GIT_COMMITTER_DATE="2026-01-05T16:00:00Z" \
    git commit -q -m "docs: mention Python version requirement"

echo "Created mock repository at: $REPO_DIR"
git --no-pager log --oneline
