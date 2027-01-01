"""Deterministic labels. Never put shell text, URLs, prompts or output in the outbox."""

import re

_ACTIONS = {
    "git status": "Check repository status", "git diff": "Review changes",
    "git log": "Review commit history", "git branch": "Inspect or update branches",
    "git fetch": "Fetch repository updates", "git show": "Inspect a Git object",
    "npm run build": "Build the project", "npm run typecheck": "Check types",
    "npm run test": "Run tests", "npm test": "Run tests", "npm ci": "Install locked dependencies",
    "python -m pytest": "Run Python tests", "pytest": "Run Python tests",
    "docker ps": "List containers", "docker logs": "Read container logs",
    "docker compose ps": "Check Compose services", "systemctl status": "Check service status",
    "journalctl": "Read system logs", "get-winevent": "Read Windows events",
    "get-service": "Check services", "get-process": "Inspect processes",
    "df": "Check disk space", "du": "Measure disk usage", "get-psdrive": "Check drive usage",
    "uptime": "Check uptime", "pwd": "Check the working directory",
    "ls": "List directory contents", "dir": "List directory contents",
    "get-childitem": "List directory contents", "rg --files": "List project files",
    "rg": "Search files", "grep": "Search text", "select-string": "Search text",
    "get-content": "Read file contents", "tail": "Read the end of a file",
}
_FILES = {"read_file": "Read", "generate_file": "Create", "post_file": "Share"}
_PROCESS = {"poll": "Check process output", "start": "Start a process",
            "write": "Send process input", "kill": "Stop a process",
            "list": "List background processes"}
_LANGUAGES = {"powershell": "PowerShell", "python": "Python", "python3": "Python",
              "bash": "Bash", "sh": "shell", "node": "Node.js", "ruby": "Ruby", "perl": "Perl"}


def activity_label(tool, arguments):
    """Use only recognised operations and short file names, not guesses about success or intent."""
    if tool in ("run_command", "run_command_multi"):
        command = arguments.get("command")
        if isinstance(command, str):
            # Recognise a common directory prefix without treating a string inside
            # `echo ...` or a script as the action. Never include a command argument.
            head = command[:512].strip().lower()
            if re.match(r"^(?:cd|set-location|pushd)\s", head):
                head = re.split(r";|&&|\n", head, maxsplit=1)[-1].lstrip()
            words = re.split(r"[;|&\n]", head, maxsplit=1)[0].split(maxsplit=3)
            for length in range(min(3, len(words)), 0, -1):
                action = _ACTIONS.get(" ".join(words[:length]))
                if action:
                    return action
    elif tool == "run_script":
        language = arguments.get("interpreter")
        if isinstance(language, str) and language in _LANGUAGES:
            return f"Run a {_LANGUAGES[language]} script"
    elif tool in _FILES:
        path = arguments.get("filename" if tool == "generate_file" else "path")
        if isinstance(path, str):
            name = path.replace("\\", "/").rsplit("/", 1)[-1]
            if re.fullmatch(r"[\w. -]{1,72}", name) and "." in name and name.strip(". "):
                label = f"{_FILES[tool]} {name}"
                line = arguments.get("start_line")
                if tool == "read_file" and type(line) is int and 1 < line < 10**12:
                    label += f" from line {line}"
                return label
    elif tool == "manage_process":
        payload = arguments.get("payload")
        action = payload.get("action") if isinstance(payload, dict) else None
        if isinstance(action, str) and action in _PROCESS:
            return _PROCESS[action]
    elif tool == "apply_patch":
        patch = arguments.get("patch_text")
        if isinstance(patch, str):
            count = len(re.findall(r"^\*\*\* (?:Update|Add|Delete) File: ", patch, re.M))
            if count:
                return f"Patch {count} file{'s' if count != 1 else ''}"
    # The renderer also supplies human labels for older snapshots containing only the name.
    return tool
