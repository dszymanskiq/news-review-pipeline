import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

AGENT_COMMANDS: dict[str, tuple[str, ...]] = {
    "hermes": (
        "hermes",
        "chat",
        "--quiet",
        "--oneshot",
        "--ignore-rules",
        "--toolsets",
        "search",
        "--query-file",
        "-",
    ),
    "codex": (
        "codex",
        "--ask-for-approval",
        "never",
        "exec",
        "--sandbox",
        "read-only",
        "--ephemeral",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--output-last-message",
        "{response_file}",
        "-",
    ),
    "deepseek-harness": ("dsh", "--profile", "headless", "{prompt}"),
    "opencode": ("opencode", "run", "--format", "json", "{prompt}"),
    "claude-code": ("claude", "-p", "--tools", "", "--output-format", "text"),
    "gemini-cli": ("gemini", "--prompt", "{prompt}", "--output-format", "text"),
}

PAGE_AGENT_COMMANDS = {
    **AGENT_COMMANDS,
    "hermes": (
        "hermes",
        "chat",
        "--quiet",
        "--oneshot",
        "--ignore-rules",
        "--toolsets",
        "web",
        "--query-file",
        "-",
    ),
    "codex": ("codex", "--search", *AGENT_COMMANDS["codex"][1:]),
    "claude-code": (
        "claude",
        "-p",
        "--tools",
        "WebFetch,WebSearch",
        "--allowedTools",
        "WebFetch,WebSearch",
        "--output-format",
        "text",
    ),
}


@dataclass(frozen=True)
class AgentSettings:
    driver: str
    command: tuple[str, ...]
    timeout_seconds: int


def run_agent(
    settings: AgentSettings, prompt: str, *, browse: bool = False, compact: bool = False
) -> str:
    """Run the selected CLI in a temporary directory and return its final answer."""
    configured_command = settings.command
    commands = PAGE_AGENT_COMMANDS if browse else AGENT_COMMANDS
    command = configured_command or commands[settings.driver]
    if compact and not configured_command:
        if settings.driver == "codex":
            options = ("-c", 'model_reasoning_effort="low"')
            if not browse:
                options = (*options, "-c", 'web_search="disabled"')
            command = ("codex", *options, *command[1:])
        elif settings.driver == "hermes":
            command = (
                *command,
                "--reasoning",
                "low",
                "--max-turns",
                "3" if browse else "1",
            )
    with TemporaryDirectory(prefix="news-review-agent-") as directory:
        response_file = Path(directory) / "response.txt"
        replacements = {"{prompt}": prompt, "{response_file}": str(response_file)}
        argv = [replacements.get(argument, argument) for argument in command]
        env = {key: value for key, value in os.environ.items() if not key.startswith("NEWS_REVIEW_")}
        if not configured_command and settings.driver == "opencode":
            permissions = {"*": "deny"}
            if browse:
                permissions.update(webfetch="allow", websearch="allow")
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps({"permission": permissions})

        try:
            result = subprocess.run(
                argv,
                input="" if "{prompt}" in command else prompt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=settings.timeout_seconds,
                cwd=directory,
                env=env,
                check=False,
            )
        except FileNotFoundError as error:
            raise ValueError(
                f"{settings.driver} executable {argv[0]!r} is unavailable"
            ) from error
        except subprocess.TimeoutExpired as error:
            raise ValueError(
                f"{settings.driver} timed out after {settings.timeout_seconds}s"
            ) from error

        if result.returncode:
            raise ValueError(
                f"{settings.driver} exited with status {result.returncode}"
            )
        if "{response_file}" in command:
            if not response_file.is_file():
                raise ValueError(f"{settings.driver} returned no response file")
            return response_file.read_text(encoding="utf-8")
        if not configured_command and settings.driver == "opencode":
            events = (
                json.loads(line) for line in result.stdout.splitlines() if line.strip()
            )
            return "".join(
                event["part"]["text"] for event in events if event["type"] == "text"
            )
        return result.stdout
