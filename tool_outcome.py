"""Typed results created by tool code, never inferred from model text."""
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ToolOutcome:
    """Evidence describes facts checked by the producing tool, not promises."""

    state: Literal["done", "unverified", "failed"]
    message: str
    evidence: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.state not in ("done", "unverified", "failed"):
            raise ValueError("Invalid tool outcome state")
        if not isinstance(self.evidence, tuple) or any(
                not isinstance(item, str) for item in self.evidence):
            raise TypeError("Tool outcome evidence must be a tuple of strings")
        if self.state == "done" and (
                not self.evidence or any(not item.strip() for item in self.evidence)):
            raise ValueError("Done requires nonempty checked evidence")

    @property
    def completed(self) -> bool:
        return self.state == "done"

    def __str__(self) -> str:
        return f"[Tool outcome: {self.state}] {self.message}"


def render_tool_output(output: object) -> str:
    """Preserve legacy strings; render typed objects without deserializing text."""
    return output if isinstance(output, str) else str(output)
