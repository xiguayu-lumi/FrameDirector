"""Run the project's allowlisted Skills through their JSON stdin interface."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ALLOWED_SKILLS = frozenset(
    {
        "event-planner",
        "photo-triager",
        "photo-rescuer",
        "gallery-publisher",
    }
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class SkillRunResult:
    exit_code: int
    stdout: str
    stderr: str


class SkillRunError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int,
        stdout: str = "",
        stderr: str = "",
        exit_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code


def run_skill(skill_name: str, payload: dict[str, Any]) -> SkillRunResult:
    """Invoke one allowlisted Skill without passing user input through a shell."""
    if skill_name not in ALLOWED_SKILLS:
        raise SkillRunError(
            "skill_not_allowed",
            f"Skill '{skill_name}' is not in the allowlist.",
            status_code=404,
        )

    script_path = PROJECT_ROOT / "skills" / skill_name / "run.py"
    if not script_path.is_file():
        raise SkillRunError(
            "skill_runner_not_found",
            f"The runner for Skill '{skill_name}' was not found.",
            status_code=503,
        )

    try:
        completed = subprocess.run(
            [sys.executable, str(script_path), "--json-stdin"],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=PROJECT_ROOT,
            shell=False,
            check=False,
        )
    except OSError as exc:
        raise SkillRunError(
            "skill_start_failed",
            f"Could not start Skill '{skill_name}': {exc}",
            status_code=502,
        ) from exc

    return SkillRunResult(
        exit_code=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )
