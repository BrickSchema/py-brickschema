#!/bin/bash
set -euo pipefail

if [ "$#" -ne 2 ]; then
    echo "Usage: $0 <old_version> <new_version>" >&2
    exit 1
fi

old_version=$1
new_version=$2

python3 - "$old_version" "$new_version" <<'EOF'
from pathlib import Path
import sys

old_version, new_version = sys.argv[1], sys.argv[2]
path = Path("pyproject.toml")
text = path.read_text()
old_line = f'version = "{old_version}"'
new_line = f'version = "{new_version}"'
if old_line not in text:
    raise SystemExit(f"Expected {old_line!r} in pyproject.toml")
path.write_text(text.replace(old_line, new_line, 1))
EOF
