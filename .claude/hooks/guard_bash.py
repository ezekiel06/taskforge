"""PreToolUse hook: blocks risky shell commands. Exit 2 = block (reason on stderr)."""
import json, re, sys

try:
    data = json.load(sys.stdin)
    cmd = (data.get("tool_input") or {}).get("command") or ""
except Exception:
    print("Blocked: could not read hook input", file=sys.stderr)
    sys.exit(2)

rules = [
    (r"\bgit\s+push\b", "Agents don't push. Zeke pushes and approves merges."),
    (r"\bgit\s+merge\b", "Agents don't merge. Zeke approves merges."),
    (r"\bgh\s+pr\s+merge\b", "Agents don't merge PRs. Zeke clicks Merge."),
    (r"\bgh\s+(api|ruleset|repo\s+edit)\b", "Agents don't change GitHub settings."),
    (r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r", "Recursive force delete is blocked."),
    (r"\bkubectl\s+(apply|delete)\b|\bdocker\s+push\b", "Deploys need Zeke's approval."),
    (r"(^|[\s/\\])\.env(\s|$)", "Agents don't touch .env files."),
]
for pattern, reason in rules:
    if re.search(pattern, cmd):
        print("Blocked: " + reason, file=sys.stderr)
        sys.exit(2)
sys.exit(0)
