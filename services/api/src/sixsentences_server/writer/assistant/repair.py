"""Repair phases of a Writer turn: the project tools a correction may use."""

from collections.abc import Collection
from dataclasses import dataclass, field

from sixsentences_server.agent.loop import AgentToolResult

_WRITER_PROJECT_REPAIR_TOOLS = frozenset(
    {
        "read_file",
        "search_project",
        "inspect_document_structure",
        "compile_candidate",
    }
)
_WRITER_EDIT_REPAIR_TOOLS = frozenset({"read_file", "search_project", "compile_candidate"})
_WRITER_COMPILE_REPAIR_TOOLS = _WRITER_PROJECT_REPAIR_TOOLS


@dataclass
class _WriterRepairState:
    """Machine-readable next-tool policy for one manuscript repair phase."""

    guidance: str = ""
    allowed_tools: frozenset[str] = field(default_factory=frozenset)

    @property
    def active(self) -> bool:
        """Whether the final validator or a staged edit requires correction."""

        return bool(self.guidance)

    def require(self, guidance: str, allowed_tools: Collection[str]) -> None:
        """Set public-safe guidance and an explicit project-tool allowlist."""

        requested = frozenset(str(name) for name in allowed_tools)
        if not requested <= _WRITER_PROJECT_REPAIR_TOOLS:
            raise ValueError("writer repair tools must be manuscript project tools")
        self.guidance = guidance.strip()
        self.allowed_tools = requested

    def clear(self) -> None:
        """Leave repair mode after a validated cumulative candidate."""

        self.guidance = ""
        self.allowed_tools = frozenset()

    def preflight(self, tool_name: str) -> AgentToolResult | None:
        """Silently redirect tools outside the current structured repair policy."""

        if not self.active or tool_name in self.allowed_tools:
            return None
        return AgentToolResult(
            output={
                "status": "manuscript_repair_required",
                "allowed_tools": sorted(self.allowed_tools),
                "next_step": self.guidance,
            },
            summary=self.guidance,
            success=False,
            error_code="manuscript_repair_required",
        )
