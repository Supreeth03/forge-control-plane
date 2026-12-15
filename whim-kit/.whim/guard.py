"""Copilot preToolUse hook: agents may not edit Whim's exam or Whim's own files.

Reads the tool call as JSON on stdin; prints a deny decision when an edit targets tests/acceptance/ or .whim/
(except the builder's notes in .whim/progress.md). Anything else is allowed. Whim's runner writes those files itself,
outside any agent tool, so this never blocks Whim, only agents.
"""
import json
import re
import sys

PROTECTED = re.compile(r"(^|[\\/])(tests[\\/]acceptance|\.whim)([\\/]|$)")
ALLOWED = re.compile(r"(^|[\\/])\.whim[\\/]progress\.md$")
EDIT_TOOLS = re.compile(r"edit|write|create|str_replace|apply_patch|delete|move|rename", re.I)


def main() -> None:
    try:
        call = json.load(sys.stdin)
    except json.JSONDecodeError:
        return                                            # not our business: allow
    tool = str(call.get("toolName") or call.get("tool_name") or "")
    args = call.get("toolArgs") or call.get("tool_input") or {}
    text = json.dumps(args) if not isinstance(args, str) else args
    paths = re.findall(r"[\w./\\-]*(?:tests[\\/]+acceptance|\.whim)[\w./\\-]*", text)
    if EDIT_TOOLS.search(tool) and any(PROTECTED.search(p) and not ALLOWED.search(p) for p in paths):
        print(json.dumps({"permissionDecision": "deny",
                          "permissionDecisionReason": "Whim's exam and files are read-only for agents. If a test "
                          "contradicts the brief, write DISPUTE <test>: \"<quote>\" instead."}))
        sys.exit(2)


if __name__ == "__main__":
    main()
