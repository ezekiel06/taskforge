"""PreToolUse hook for Edit/Write: blocks writing secrets files. Exit 2 = block."""
import json, os, sys

try:
    data = json.load(sys.stdin)
    path = (data.get("tool_input") or {}).get("file_path") or ""
except Exception:
    print("Blocked: could not read hook input", file=sys.stderr)
    sys.exit(2)

name = os.path.basename(path).lower()
if name == ".env" or (name.startswith(".env.") and name != ".env.example") or name.endswith((".pem", ".key")):
    print("Blocked: agents don't write secrets files (" + name + ").", file=sys.stderr)
    sys.exit(2)
sys.exit(0)
