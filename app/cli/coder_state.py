"""Persistent state and event projection for the BEAST Coder TLI."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.cli.coder_client import RuntimeEvent


REQUIRED_COMMANDS = (
    "help",
    "copy",
    "mouse",
    "ask",
    "review",
    "edit",
    "agent",
    "subject",
    "context",
    "compact",
    "budget",
    "thinking",
    "permission",
    "expand",
    "less",
    "beastie",
    "model",
    "provider",
    "skills",
    "mcp",
    "tools",
    "workspace",
    "status",
    "next",
    "auto",
    "diff",
    "apply",
    "agents",
    "sessions",
    "history",
    "new",
    "rename",
    "approvals",
    "approve",
    "clear",
    "exit",
)

COMMAND_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("RUN", (
        ("agent", "Autonomous coding loop (default for plain text)"),
        ("ask", "Read-only question about the workspace"),
        ("review", "Review an attached file, read-only"),
        ("edit", "Make one bounded edit"),
        ("next", "Advance the current run one turn"),
        ("auto", "Autopilot on/off (workspace-bounded approvals)"),
        ("apply", "Apply the last verified isolated diff to the workspace"),
        ("diff", "Toggle the live red/green diff panel"),
        ("ide", "Probe IDE compatibility: languages, notebooks, SSH, containers, extensions"),
        ("agents", "Open the agent/swarm menu (or press ↓)"),
    )),
    ("CONTEXT", (
        ("context", "Show visible history and session identity"),
        ("compact", "Archive and compress the visible history"),
        ("budget", "Show context budget and token estimate"),
        ("subject", "Set a short subject for this session"),
        ("btw", "Add a side context note without starting an agent run"),
        ("permission", "Nuke or restore per-call approval prompts (/permission off|on)"),
        ("clear", "Rotate the session and clear the transcript"),
    )),
    ("SESSIONS", (
        ("sessions", "List saved sessions"),
        ("history", "Inspect durable execution events: /history [run_id]"),
        ("new", "Archive this conversation and start a new session"),
        ("rename", "Rename the current session"),
    )),
    ("RUNTIME", (
        ("provider", "List or select a provider"),
        ("model", "Show or select a model"),
        ("skills", "List or invoke a Meta Skill"),
        ("mcp", "Inspect MCP or call a tool"),
        ("tools", "List tools for the last run"),
        ("status", "Runtime status for the last run"),
        ("workspace", "Show or switch the workspace"),
        ("approvals", "Show pending approvals"),
        ("approve", "Approve a pending action"),
    )),
    ("VIEW", (
        ("expand", "Expand runtime event details"),
        ("less", "Collapse runtime event details"),
        ("beastie", "Expand the original BEAST mascot"),
        ("copy", "Copy: /copy run|answer|diff|selection|file|code [N]|command [N]|event N|thinking"),
        ("mouse", "Mouse capture off|on: off lets your terminal select/copy text natively"),
        ("exit", "Exit the TLI"),
    )),
)



@dataclass(frozen=True)
class SlashCommand:
    name: str
    argument: str = ""


def parse_slash_command(text: str) -> SlashCommand:
    value = str(text or "").strip()
    if not value.startswith("/"):
        raise ValueError("slash command must start with /")
    name, _, argument = value[1:].partition(" ")
    normalized = name.strip().lower()
    if normalized not in REQUIRED_COMMANDS:
        raise ValueError(f"unknown command: /{normalized}")
    return SlashCommand(normalized, argument.strip())


@dataclass(frozen=True)
class CoderSettings:
    workspace: Path
    provider: str = "ollama"
    model: str = "beast-auto"
    session_id: str = ""
    last_run_id: str = ""
    auto_mode: bool = True
    session_title: str = ""

    def __post_init__(self) -> None:
        workspace = Path(self.workspace).expanduser().resolve()
        if not workspace.is_dir():
            raise ValueError(f"workspace must be an existing directory: {workspace}")
        object.__setattr__(self, "workspace", workspace)
        object.__setattr__(self, "provider", str(self.provider or "ollama").strip())
        model = str(self.model or "beast-auto").strip()
        if self.provider.lower() in {"nvidia_nim", "nim", "local_nim"}:
            from app.kernel.compute.nim_picker import canonical_nim_model

            model = canonical_nim_model(model)
        object.__setattr__(self, "model", model)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["workspace"] = str(self.workspace)
        return payload


class ConversationStore:
    """Workspace-scoped Coder settings and visible transcript."""

    def __init__(self, workspace: str | Path) -> None:
        root = Path(workspace).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"workspace must be an existing directory: {root}")
        self.workspace = root
        self.state_dir = root / ".beast" / "coder"
        self.settings_path = self.state_dir / "settings.json"
        self.conversation_path = self.state_dir / "conversation.json"
        self.sessions_dir = self.state_dir / "sessions"

    @staticmethod
    def _read_object(path: Path, default: Any) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return default

    def _atomic_write(self, path: Path, payload: Any) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=self.state_dir
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, sort_keys=True, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    def save_settings(self, settings: CoderSettings) -> None:
        if settings.workspace != self.workspace:
            raise ValueError("settings workspace does not match conversation store")
        self._atomic_write(self.settings_path, settings.to_dict())

    def load_settings(self) -> CoderSettings:
        payload = self._read_object(self.settings_path, {})
        if not isinstance(payload, dict):
            payload = {}
        return CoderSettings(
            workspace=self.workspace,
            provider=str(payload.get("provider") or "ollama"),
            model=str(payload.get("model") or "beast-auto"),
            session_id=str(payload.get("session_id") or ""),
            last_run_id=str(payload.get("last_run_id") or ""),
            auto_mode=bool(payload.get("auto_mode", True)),
            session_title=str(payload.get("session_title") or ""),
        )

    def messages(self) -> list[dict[str, Any]]:
        payload = self._read_object(self.conversation_path, {"messages": []})
        rows = payload.get("messages") if isinstance(payload, dict) else []
        return [dict(row) for row in rows if isinstance(row, dict)]

    def append(
        self, role: str, content: str, *, metadata: dict[str, Any] | None = None
    ) -> None:
        rows = self.messages()
        rows.append(
            {
                "role": str(role),
                "content": str(content),
                "metadata": dict(metadata or {}),
            }
        )
        self._atomic_write(self.conversation_path, {"messages": rows})

    def clear(self) -> None:
        self._atomic_write(self.conversation_path, {"messages": []})

    def replace_messages(self, rows: list[dict[str, Any]]) -> None:
        self._atomic_write(self.conversation_path, {"messages": [dict(row) for row in rows]})

    @staticmethod
    def _slug(value: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", str(value or "").strip().lower()).strip("-")
        return cleaned[:48] or "session"

    def archive_session(self, title: str = "") -> dict[str, Any] | None:
        """Move the visible transcript into a durable, resumable session file."""
        rows = self.messages()
        if not rows:
            return None
        stamp = time.strftime("%Y%m%d-%H%M%S")
        session_id = f"{stamp}-{self._slug(title)}"
        path = self.sessions_dir / f"{session_id}.json"
        self._atomic_write(path, {
            "session_id": session_id,
            "title": str(title or session_id)[:120],
            "created": stamp,
            "workspace": str(self.workspace),
            "messages": rows,
        })
        self.clear()
        return {"session_id": session_id, "title": str(title or session_id)[:120],
                "messages": len(rows), "path": str(path)}

    def list_sessions(self) -> list[dict[str, Any]]:
        sessions: list[dict[str, Any]] = []
        if not self.sessions_dir.is_dir():
            return sessions
        for path in sorted(self.sessions_dir.glob("*.json"), reverse=True):
            payload = self._read_object(path, {})
            if not isinstance(payload, dict):
                continue
            messages = payload.get("messages") if isinstance(payload.get("messages"), list) else []
            sessions.append({
                "session_id": str(payload.get("session_id") or path.stem),
                "title": str(payload.get("title") or path.stem),
                "created": str(payload.get("created") or ""),
                "messages": len(messages),
            })
        return sessions[:50]

    def load_session(self, session_id: str) -> dict[str, Any] | None:
        candidate = self.sessions_dir / f"{Path(session_id).name}.json"
        payload = self._read_object(candidate, {})
        if not isinstance(payload, dict):
            return None
        rows = payload.get("messages") if isinstance(payload.get("messages"), list) else []
        self.replace_messages([dict(row) for row in rows if isinstance(row, dict)])
        return payload



@dataclass(frozen=True)
class ProjectedEvent:
    kind: str
    text: str = ""
    sequence: int = 0
    status: str = ""
    tool_id: str = ""
    executed: bool = False
    success: bool = False
    receipt: dict[str, str] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)


# Progress lines projected as "advisory" that are not answers (kept out of run history).
PROGRESS_LINE = re.compile(r"^(Skipped repeat read|Verifying edits:|Wrapping up:|Located item|Batched edit|"
                           r"All checklist items handled|Same \S+ call|Unknown tool|Diagnostics in|"
                           r"Step limit reached|Act phase:|Checklist \d+/\d+|Edit reverted|\S+ needs the isolated worktree)")


def is_history_row(entry: dict[str, Any]) -> bool:
    """Transcript rows worth sending as run history.

    A non-terminal turn stores its last progress line ("Skipped repeat read: ...") as an
    assistant row; run agent-a615d0b5-c09297ce06db got eight of those as its history and
    never saw the suggestions it was asked to implement."""
    metadata = entry.get("metadata") or {}
    if metadata.get("streaming"):
        return False
    if entry.get("role") == "assistant" and (metadata.get("turn_complete") is False
                                             or PROGRESS_LINE.match(str(entry.get("content") or "").strip())):
        return False
    return True


def project_runtime_event(event: RuntimeEvent) -> ProjectedEvent:
    data = event.data if isinstance(event.data, dict) else {}
    payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
    sequence = int(data.get("sequence") or event.event_id or 0)
    if event.event == "agent.planner.review_incomplete":
        coverage = str(payload.get("coverage") or "")
        error = str(payload.get("error") or "No grounded file answer was accepted.")
        return ProjectedEvent("answer_error", error + (f" Coverage: {coverage}." if coverage else ""),
                              sequence, details=payload)
    if event.event == "agent.coder.completed":
        return ProjectedEvent(
            "advisory", str(payload.get("summary") or "Direct coder completed."),
            sequence, details=payload,
        )
    if event.event == "agent.coder.final_report":
        return ProjectedEvent(
            "advisory", str(payload.get("summary") or "Direct coder stopped without an answer."),
            sequence, status="budget_exhausted", details=payload,
        )
    if event.event == "agent.coder.finishing":
        return ProjectedEvent(
            "advisory", "Wrapping up: " + str(payload.get("reason") or "turn budget nearly spent"),
            sequence, details=payload,
        )
    if event.event == "agent.coder.checklist":
        items = payload.get("items") or []
        marks = " ".join(f"{'✓' if i.get('done') else ('–' if i.get('skipped') else '☐')}{i.get('n')}"
                         for i in items if isinstance(i, dict))
        nxt = next((i for i in items if isinstance(i, dict) and not i.get("done") and not i.get("skipped")), None)
        text = f"Checklist {payload.get('done', 0)}/{payload.get('total', len(items))}: {marks}"
        if nxt:
            text += f" · next: {nxt.get('n')}. {str(nxt.get('title') or '')[:80]}"
        return ProjectedEvent("advisory", text, sequence, details=payload)
    if event.event == "agent.coder.act_phase":
        reason = str(payload.get("reason") or "")
        text = (f"Act phase: {reason}, asking for the edit now" if reason.endswith("located")
                else "Act phase: text already in memory, asking for the edit now")
        return ProjectedEvent("advisory", text, sequence, details=payload)
    if event.event == "agent.coder.invalid_tool":
        return ProjectedEvent("advisory", f"Unknown tool {payload.get('tool_id')}: sent the model the valid list",
                              sequence, details=payload)
    if event.event == "agent.coder.edit_reverted":
        return ProjectedEvent("advisory", f"Edit reverted: {payload.get('path')} would not parse "
                              f"({payload.get('message')} at line {payload.get('line')}); file restored",
                              sequence, details=payload)
    if event.event == "agent.coder.doom_loop":
        return ProjectedEvent("advisory", f"Same {payload.get('tool_id')} call {payload.get('repeats')}x: told the model to act",
                              sequence, details=payload)
    if event.event == "agent.coder.diagnostics":
        return ProjectedEvent("advisory", f"Diagnostics in {payload.get('path')}: "
                              + "; ".join(str(m) for m in (payload.get("messages") or [])[:2]), sequence, details=payload)
    if event.event == "agent.coder.step_limit_summary":
        return ProjectedEvent("advisory", "Step limit reached: tools off, summarising done and left",
                              sequence, details=payload)
    if event.event == "agent.coder.prelocate":
        return ProjectedEvent("advisory", f"Located item {payload.get('item')}: {payload.get('path')}:"
                              f"{payload.get('line')} (loaded lines {payload.get('start')}-{payload.get('end')})",
                              sequence, details=payload)
    if event.event == "agent.coder.batch_edit":
        return ProjectedEvent("advisory", f"Batched edit for item {payload.get('item') or '?'} on "
                              f"{payload.get('path')} ({payload.get('remaining', 0)} more queued)",
                              sequence, details=payload)
    if event.event == "agent.coder.runtime_finish":
        return ProjectedEvent("advisory", f"All checklist items handled ({payload.get('edits', 0)} edits); "
                              "verifying and finishing without another model turn", sequence, details=payload)
    if event.event == "agent.coder.auto_bind":
        return ProjectedEvent("advisory", f"{payload.get('requested_tool')} needs the isolated worktree: "
                              "binding it once now", sequence, details=payload)
    if event.event == "agent.coder.auto_verify":
        return ProjectedEvent("advisory", "Verifying edits: applicable automatic checks on "
                              + ", ".join(str(p) for p in payload.get("paths") or []), sequence, details=payload)
    if event.event == "agent.coder.duplicate_read_skipped":
        return ProjectedEvent(
            "advisory", "Skipped repeat read: " + str(payload.get("reason") or "")[:300],
            sequence, tool_id=str(payload.get("tool_id") or ""), details=payload,
        )
    if event.event == "agent.coder.tool_rejected":
        return ProjectedEvent(
            "action_rejected", str(payload.get("message") or ""), sequence,
            tool_id=str(payload.get("tool_id") or ""), details=payload,
        )
    if event.event == "agent.coder.runtime_unavailable":
        return ProjectedEvent(
            "advisory", str(payload.get("message") or ""), sequence, details=payload,
        )
    if event.event == "agent.coder.provider_paused":
        return ProjectedEvent(
            "advisory",
            "Coding model unavailable: " + str(payload.get("message") or payload.get("reason") or "retry with /next")[:300],
            sequence, status="paused", details=payload,
        )
    if event.event == "agent.run.advisory":
        return ProjectedEvent("advisory", str(payload.get("text") or ""), sequence, details=payload)
    crystal_events = {
        "agent.crystal.aborted": ("skipped", "execution", "Native crystal aborted"),
        "agent.crystal.refused": ("skipped", "eligibility", "Native crystal refused"),
        "agent.crystal.negative_recorded": ("fired", "postflight", "Scoped negative recorded"),
        "agent.crystal.negative_applied": ("skipped", "eligibility", "Prior scoped negative blocked activation"),
        "agent.route.decision": ("observed", "eligibility", "Crystal route nomination"),

        # Promoted family / lattice runtime. These are first-class execution
        # events, not hidden implementation details: the operator must be able
        # to see discovery, nomination, every lattice stage, verification, and
        # terminal outcome in /last and the inline tool stream.
        "agent.family_crystal.target_derived": (
            "observed", "eligibility", "Implementation target derived from verifier evidence"
        ),
        "agent.family_crystal.discovery": (
            "observed", "eligibility", "Family crystal discovery"
        ),
        "agent.family_crystal.nominated": (
            "fired", "eligibility", "Promoted family crystal nominated"
        ),
        "agent.family_crystal.not_nominated": (
            "skipped", "eligibility", "Family crystal not nominated"
        ),
        "agent.family_crystal.stage.started": (
            "fired", "execution", "Family crystal stage started"
        ),
        "agent.family_crystal.stage.verified": (
            "fired", "execution", "Family crystal stage verified"
        ),
        "agent.family_crystal.completed": (
            "fired", "postflight", "Promoted family crystal completed"
        ),
        "agent.family_lattice.selected": (
            "fired", "eligibility", "Crystal lattice selected"
        ),
        "agent.family_lattice.expanded": (
            "observed", "eligibility", "Crystal lattice topology"
        ),
        "agent.family_lattice.stage.started": (
            "fired", "execution", "Lattice stage started"
        ),
        "agent.family_lattice.stage.verified": (
            "fired", "execution", "Lattice stage verified"
        ),
        "agent.family_lattice.completed": (
            "fired", "postflight", "Crystal lattice completed"
        ),
        "agent.family_lattice.refused": (
            "skipped", "execution", "Crystal lattice refused"
        ),
        "agent.compound_crystal.fragment.admitted": (
            "fired", "execution", "Compound patch fragment admitted"
        ),
        "agent.compound_crystal.stage.admitted": (
            "fired", "execution", "Compound proof stage admitted"
        ),
        "agent.compound_crystal.completed": (
            "fired", "postflight", "Compound proof DAG completed"
        ),
        "agent.compound_crystal.refused": (
            "skipped", "execution", "Compound proof DAG refused"
        ),
        "agent.family_crystal.refused": (
            "skipped", "execution", "Family crystal refused"
        ),
        "agent.family_crystal.execution_fault": (
            "refused", "execution", "Family crystal execution fault"
        ),
        "agent.crystal.fail_closed": (
            "refused", "execution", "Crystal execution failed closed"
        ),
        "agent.crystal.tool.dispatched": (
            "fired", "execution", "Crystal tool dispatched"
        ),

        "agent.episode.sealed": ("fired", "postflight", "Episode sealed"),
    }
    if event.event in crystal_events:
        status, stage, headline = crystal_events[event.event]
        capability = event.event.removeprefix("agent.")
        reason = str(payload.get("reason") or payload.get("route") or "")

        # Surface family/lattice evidence instead of reducing it to an opaque
        # integration event. Fields are intentionally tolerant because older
        # and newer crystal receipts use slightly different names.
        family = str(
            payload.get("task_family")
            or payload.get("family")
            or payload.get("component_family")
            or payload.get("child_family")
            or ""
        )
        crystal_id = str(payload.get("crystal_id") or payload.get("composite_id") or "")
        child_id = str(payload.get("child_id") or "")

        stage_index = payload.get("stage_index", payload.get("index"))
        stage_count = payload.get("stage_count", payload.get("total_stages"))
        if stage_index is not None:
            try:
                shown_stage = int(stage_index) + 1
            except (TypeError, ValueError):
                shown_stage = stage_index
            stage_text = (
                f"stage {shown_stage}/{stage_count}"
                if stage_count is not None
                else f"stage {shown_stage}"
            )
        else:
            stage_text = ""

        before = payload.get("failures_before")
        after = payload.get("failures_after")
        reduction = (
            f"failures {before}→{after}"
            if before is not None and after is not None
            else ""
        )

        similarity = payload.get("similarity")
        similarity_text = (
            f"similarity={similarity}"
            if similarity is not None
            else ""
        )

        label = " · ".join(
            part for part in (
                headline,
                family,
                stage_text,
                reduction,
                similarity_text,
                reason,
                crystal_id,
                child_id,
                str(payload.get("tool_id") or ""),
                str(payload.get("path") or ""),
            )
            if part
        )
        if event.event == "agent.episode.sealed" and data.get("run_id"):
            label += f" · {data['run_id']}"
        return ProjectedEvent("integration", label, sequence, status=status, tool_id=capability,
                              executed=event.event == "agent.crystal.completed",
                              success=status == "fired", details={**payload, "stage": stage, "capability": capability})
    if event.event.startswith("agent.integration.") or event.event == "agent.stream.interception":
        capability = str(payload.get("capability") or "stream.interception")
        if event.event == "agent.stream.interception":
            default_status = "fired" if payload.get("upstream_cancel_requested") is True else "skipped"
        else:
            default_status = event.event.rsplit(".", 1)[-1]
        status = str(payload.get("status") or default_status)
        reason = str(payload.get("reason") or payload.get("stop_reason") or "")
        stage = str(payload.get("stage") or "")
        text = " · ".join(value for value in (status, stage, reason) if value)
        checks = payload.get("checks")
        if capability == "quality_cascade" and isinstance(checks, list):
            issues = [
                f"{check.get('name')} ({check.get('status')}): {check.get('reason')}"
                for check in checks[:16]
                if isinstance(check, dict) and check.get("status") in {"failed", "warning", "skipped"}
            ]
            if issues:
                text += " · " + " | ".join(issues)
        return ProjectedEvent("integration", text, sequence, status=status, tool_id=capability,
                              executed=status == "fired" and stage in {"execution", "postflight"},
                              success=status == "fired", details=payload)
    if event.event == "agent.model.delta":
        return ProjectedEvent("token", str(payload.get("text") or ""), sequence)
    if event.event == "agent.model.reasoning":
        return ProjectedEvent(
            "reasoning",
            str(payload.get("text") or ""),
            sequence,
            status=str(payload.get("status") or "thinking"),
            details=payload,
        )
    if event.event == "agent.tool.started":
        tool_id = str(payload.get("tool_id") or "BEAST governed tool")
        return ProjectedEvent(
            "tool_call",
            f"Calling {tool_id}",
            sequence,
            status="running",
            tool_id=tool_id,
            details={"arguments": payload.get("arguments") or {}},
        )
    if event.event in {"agent.tool.completed", "agent.tool.failed"}:
        observation = (
            payload.get("observation")
            if isinstance(payload.get("observation"), dict)
            else {}
        )
        tool_id = str(observation.get("tool_id") or "BEAST governed tool")
        observation_id = str(observation.get("observation_id") or "")
        evidence_digest = str(observation.get("evidence_digest") or "")
        receipted = bool(observation_id and evidence_digest)
        runtime_status = str(observation.get("status") or "")
        completed = event.event == "agent.tool.completed" and runtime_status == "completed"
        status = runtime_status or ("completed" if completed else "failed")
        if not receipted:
            status = "unverified"
        error = str(observation.get("error") or "")
        text = error or f"{tool_id} {status}"
        if not receipted:
            text = f"{tool_id} result missing durable observation receipt"
        return ProjectedEvent(
            "tool_result",
            text,
            sequence,
            status=status,
            tool_id=tool_id,
            executed=receipted,
            success=bool(receipted and completed),
            receipt=(
                {
                    "observation_id": observation_id,
                    "evidence_digest": evidence_digest,
                }
                if receipted
                else {}
            ),
            details=(
                observation.get("result")
                if isinstance(observation.get("result"), dict)
                else {}
            ),
        )
    if event.event in {"agent.verification.passed", "agent.verification.failed"}:
        passed = event.event == "agent.verification.passed" and payload.get("ok") is True and payload.get("returncode") == 0
        return ProjectedEvent("status", "Verification passed" if passed else "Verification failed or unconfirmed",
                              sequence, status="passed" if passed else "failed_or_unconfirmed",
                              success=passed, details=payload)
    if event.event == "agent.worktree.diff_ready":
        files = payload.get("files") if isinstance(payload.get("files"), list) else []
        diff = str(payload.get("diff") or "")
        added = int(payload.get("added") or 0)
        removed = int(payload.get("removed") or 0)
        return ProjectedEvent(
            "diff",
            f"{len(files)} file(s) · +{added} −{removed}",
            sequence,
            status="ready",
            tool_id="worktree.diff",
            success=True,
            details={**payload, "diff": diff, "files": [str(item) for item in files]},
        )
    if event.event == "agent.worktree.applied":
        applied = payload.get("applied") if isinstance(payload.get("applied"), list) else []
        paths = [str(item.get("path") or "") for item in applied if isinstance(item, dict)]
        return ProjectedEvent(
            "diff",
            f"Applied to workspace: {', '.join(paths[:6]) or 'no files'}",
            sequence,
            status="applied",
            tool_id="worktree.apply",
            executed=True,
            success=True,
            details={**payload, "files": paths},
        )
    if event.event == "agent.worktree.apply_blocked":
        return ProjectedEvent(
            "diff",
            f"Apply blocked: {str(payload.get('reason') or 'unsafe delivery')}",
            sequence,
            status="blocked",
            tool_id="worktree.apply",
            executed=True,
            success=False,
            details=payload,
        )
    if event.event == "agent.crystal.refused":
        return ProjectedEvent(
            "crystal",
            f"Crystal refused: {str(payload.get('reason') or 'refused')}",
            sequence,
            status="refused",
            tool_id="crystal.reuse",
            success=False,
            details=payload,
        )
    if event.event == "agent.crystal.formed":
        successes = int(payload.get("heldout_successes") or 0)
        attempts = int(payload.get("heldout_attempts") or 0)
        lattice = "lattice admitted" if payload.get("lattice_admitted") is True else "lattice not admitted"
        return ProjectedEvent(
            "crystal",
            f"Crystal formed: {str(payload.get('crystal_id') or 'crystal')} · {successes}/{attempts} held-out · {lattice}",
            sequence,
            status="formed",
            tool_id="crystal.formation",
            executed=True,
            success=bool(payload.get("status") == "promoted" and payload.get("lattice_admitted") is True),
            details=payload,
        )
    if event.event == "agent.crystal.activated":
        return ProjectedEvent(
            "crystal",
            f"Crystal activated: {str(payload.get('crystal_id') or 'crystal')} · provider bypass armed",
            sequence,
            status="activated",
            tool_id="crystal.reuse",
            executed=True,
            success=True,
            details=payload,
        )
    if event.event == "agent.crystal.completed":
        return ProjectedEvent(
            "crystal",
            f"Crystal reuse completed: {str(payload.get('crystal_id') or 'crystal')} · no provider decision required",
            sequence,
            status="reused",
            tool_id="crystal.reuse",
            executed=True,
            success=True,
            details=payload,
        )
    if event.event in {"agent.crystal.formation_refused", "agent.crystal.formation_failed"}:
        failed = event.event.endswith("failed")
        return ProjectedEvent(
            "crystal",
            f"Crystal formation {'failed' if failed else 'refused'}: {str(payload.get('reason') or payload.get('status') or 'not eligible')}",
            sequence,
            status="failed" if failed else "refused",
            tool_id="crystal.formation",
            executed=True,
            success=False,
            details=payload,
        )
    if event.event == "agent.crystal.autopromotion":
        promoted = int(payload.get("promoted_count") or 0)
        scanned = int(payload.get("scanned") or 0)
        return ProjectedEvent(
            "crystal",
            f"Crystal scan: {scanned} inspected · {promoted} promoted",
            sequence,
            status="scan",
            tool_id="crystal.autopromotion",
            executed=True,
            success=promoted > 0,
            details=payload,
        )
    if event.event == "agent.crystal.reduction_receipt":
        return ProjectedEvent(
            "crystal",
            f"Crystal reuse credited: {str(payload.get('receipt_id') or payload.get('crystal_id') or 'crystal')} · {str(payload.get('units') or '')} units",
            sequence,
            status="credited",
            tool_id="crystal.lattice",
            success=True,
            details=payload,
        )
    if event.event == "agent.crystal.reduction_failed":
        return ProjectedEvent(
            "crystal",
            f"Crystal promotion failed: {str(payload.get('reason') or 'failed')}",
            sequence,
            status="failed",
            tool_id="crystal.lattice",
            success=False,
            details=payload,
        )
    if event.event == "agent.crystal.aborted":
        return ProjectedEvent(
            "crystal",
            f"Crystal aborted: {str(payload.get('reason') or 'aborted')}",
            sequence,
            status="aborted",
            tool_id="crystal.lattice",
            success=False,
            details=payload,
        )
    status = str(payload.get("status") or data.get("state") or "")
    text = str(payload.get("text") or payload.get("message") or event.event)
    return ProjectedEvent("status", text, sequence, status=status, details=payload)
