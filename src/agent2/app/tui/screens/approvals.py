"""Modal screen for viewing and editing persisted approval rules."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from textual import events
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from agent2.app.approval import (
    READONLY_SHELL_COMMANDS,
    add_approval_rule,
    get_global_approvals_path,
    get_project_approvals_path,
    load_approval_rules,
    remove_approval_rule,
)

_KIND_ORDER = ("shell_prefix", "path_prefix", "tool")
_KIND_LABELS = {
    "shell_prefix": "Shell Prefix",
    "path_prefix": "Path Prefix",
    "tool": "Tool",
}
_KIND_PLACEHOLDERS = {
    "shell_prefix": "Shell command prefix (e.g. git status, pytest)",
    "path_prefix": "Allowed path prefix (e.g. src/, /tmp/)",
    "tool": "Tool name (e.g. file_write, shell_exec)",
}


class ApprovalsScreen(ModalScreen[None]):
    """Modal dialog for viewing, adding, editing, and deleting persisted approval rules."""

    DEFAULT_CSS = """
    ApprovalsScreen {
        align: center middle;
        background: rgba(0, 0, 0, 0.65);
    }

    #approvals-dialog {
        width: 88;
        max-width: 95%;
        height: 85%;
        max-height: 36;
        background: #161b22;
        color: #c9d1d9;
        padding: 1 2;
    }

    #approvals-header {
        height: 1;
        color: #58a6ff;
        text-style: bold;
    }

    #approvals-paths {
        height: auto;
        color: #8b949e;
        margin-bottom: 1;
    }

    #approvals-readonly {
        height: auto;
        color: #7ee787;
        margin-bottom: 1;
    }

    #approvals-list {
        height: 1fr;
        background: #0d1117;
        border: none;
        padding: 0 1;
        margin-bottom: 1;
        scrollbar-size-vertical: 1;
    }

    #approvals-list > .option-list--option-highlighted {
        background: #1f6feb;
        color: #ffffff;
        text-style: bold;
    }

    #approvals-editor {
        height: auto;
        margin-bottom: 1;
    }

    #btn-scope, #btn-kind {
        width: auto;
        min-width: 12;
        height: 1;
        min-height: 1;
        margin-right: 1;
        background: #21262d;
        color: #c9d1d9;
        border: none;
    }

    #rule-input {
        width: 1fr;
        height: 1;
        min-height: 1;
        background: #0d1117;
        color: #c9d1d9;
        border: none;
        padding: 0 1;
    }

    #approvals-actions {
        height: 1;
        margin-bottom: 1;
    }

    #approvals-actions Button {
        height: 1;
        min-height: 1;
        margin-right: 1;
        background: #21262d;
        color: #c9d1d9;
        border: none;
    }

    #approvals-actions Button:hover {
        background: #1f6feb;
        color: #ffffff;
    }

    #approvals-status {
        height: 1;
        color: #8b949e;
    }
    """

    BINDINGS = [
        Binding("escape", "handle_escape", "Close", priority=True),
    ]

    def __init__(
        self,
        *,
        cwd: Path | None = None,
        on_tool_removed: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__()
        self._cwd = cwd
        self._on_tool_removed = on_tool_removed
        self._scope: str = "project"
        self._kind: str = "shell_prefix"
        self._entries: list[tuple[str, str, str]] = []  # (scope, kind, value)
        self._editing: tuple[str, str, str] | None = None

    def _scope_path(self, scope: str) -> Path:
        if scope == "global":
            return get_global_approvals_path()
        return get_project_approvals_path(self._cwd)

    def compose(self):  # type: ignore[override]
        proj_path = get_project_approvals_path(self._cwd)
        glob_path = get_global_approvals_path()
        ro_preview = ", ".join(sorted(READONLY_SHELL_COMMANDS)[:12]) + ", …"

        with Vertical(id="approvals-dialog"):
            yield Static("🔐 Persisted Approvals Manager", id="approvals-header")
            yield Static(
                f"Project: {proj_path}\nGlobal:  {glob_path}",
                id="approvals-paths",
            )
            yield Static(
                f"Auto-approved read-only shell commands: {ro_preview}",
                id="approvals-readonly",
            )
            yield OptionList(id="approvals-list")
            with Horizontal(id="approvals-editor"):
                yield Button("Scope: Project", id="btn-scope")
                yield Button("Type: Shell Prefix", id="btn-kind")
                yield Input(
                    placeholder=_KIND_PLACEHOLDERS[self._kind],
                    id="rule-input",
                )
            with Horizontal(id="approvals-actions"):
                yield Button("Add / Save", id="btn-save")
                yield Button("Edit [e]", id="btn-edit")
                yield Button("Delete [d]", id="btn-delete")
                yield Button("Close [Esc]", id="btn-close")
            yield Static(
                "Enter: save rule · e: edit selected · d: delete selected · Esc: close",
                id="approvals-status",
            )

    def on_mount(self) -> None:
        self._refresh_list()
        self.query_one("#approvals-list", OptionList).focus()

    def _set_status(self, message: str) -> None:
        self.query_one("#approvals-status", Static).update(message)

    def _sync_editor_controls(self) -> None:
        scope_btn = self.query_one("#btn-scope", Button)
        kind_btn = self.query_one("#btn-kind", Button)
        rule_input = self.query_one("#rule-input", Input)
        scope_btn.label = f"Scope: {'Project' if self._scope == 'project' else 'Global'}"
        kind_btn.label = f"Type: {_KIND_LABELS[self._kind]}"
        rule_input.placeholder = _KIND_PLACEHOLDERS[self._kind]

    def _refresh_list(self, select_index: int | None = None) -> None:
        opt_list = self.query_one("#approvals-list", OptionList)
        opt_list.clear_options()
        self._entries.clear()

        for scope, tag in (("project", "[cyan]Project[/cyan]"), ("global", "[yellow]Global [/yellow]")):
            rules = load_approval_rules(self._scope_path(scope))
            for tool_name in sorted(rules.approved_tools):
                self._entries.append((scope, "tool", tool_name))
                opt_list.add_option(Option(f"{tag}  [dim][Tool][/dim]         {tool_name}"))
            for prefix in rules.shell_prefixes:
                self._entries.append((scope, "shell_prefix", prefix))
                opt_list.add_option(Option(f"{tag}  [dim][Shell Prefix][/dim] {prefix}"))
            for prefix in rules.path_prefixes:
                self._entries.append((scope, "path_prefix", prefix))
                opt_list.add_option(Option(f"{tag}  [dim][Path Prefix][/dim]  {prefix}"))

        if not self._entries:
            opt_list.add_option(Option("[dim](No persisted approval rules yet — add one below)[/dim]", disabled=True))
        else:
            idx = 0 if select_index is None else max(0, min(select_index, len(self._entries) - 1))
            opt_list.highlighted = idx

    def _selected_entry(self) -> tuple[int, tuple[str, str, str]] | None:
        if not self._entries:
            return None
        opt_list = self.query_one("#approvals-list", OptionList)
        idx = opt_list.highlighted
        if idx is None or idx < 0 or idx >= len(self._entries):
            return None
        return idx, self._entries[idx]

    def _save_input(self) -> None:
        rule_input = self.query_one("#rule-input", Input)
        value = rule_input.value.strip()
        if not value:
            self._set_status("Please enter a non-empty rule value.")
            return

        if self._editing is not None:
            old_scope, old_kind, old_val = self._editing
            remove_approval_rule(self._scope_path(old_scope), old_kind, old_val)
            if old_kind == "tool" and self._on_tool_removed and old_val != value:
                self._on_tool_removed(old_val)
            add_approval_rule(self._scope_path(self._scope), self._kind, value)
            self._editing = None
            rule_input.value = ""
            self._refresh_list()
            self._set_status(f"Updated rule → [{self._scope}] {_KIND_LABELS[self._kind]}: {value}")
            return

        added = add_approval_rule(self._scope_path(self._scope), self._kind, value)
        rule_input.value = ""
        self._refresh_list()
        if added:
            self._set_status(f"Added [{self._scope}] {_KIND_LABELS[self._kind]}: {value}")
        else:
            self._set_status(f"Rule already exists: [{self._scope}] {_KIND_LABELS[self._kind]}: {value}")

    def _start_edit_selected(self) -> None:
        selected = self._selected_entry()
        if selected is None:
            self._set_status("No rule selected to edit.")
            return
        _, entry = selected
        scope, kind, value = entry
        self._editing = entry
        self._scope = scope
        self._kind = kind
        self._sync_editor_controls()
        rule_input = self.query_one("#rule-input", Input)
        rule_input.value = value
        rule_input.focus()
        self._set_status(f"Editing [{scope}] {_KIND_LABELS[kind]}: {value} (Enter to save, Esc to cancel)")

    def _delete_selected(self) -> None:
        selected = self._selected_entry()
        if selected is None:
            self._set_status("No rule selected to delete.")
            return
        idx, (scope, kind, value) = selected
        removed = remove_approval_rule(self._scope_path(scope), kind, value)
        if removed:
            if kind == "tool" and self._on_tool_removed:
                self._on_tool_removed(value)
            if self._editing == (scope, kind, value):
                self._editing = None
                self.query_one("#rule-input", Input).value = ""
            self._refresh_list(select_index=idx)
            self._set_status(f"Deleted [{scope}] {_KIND_LABELS[kind]}: {value}")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-scope":
            self._scope = "global" if self._scope == "project" else "project"
            self._sync_editor_controls()
        elif btn_id == "btn-kind":
            cur_idx = _KIND_ORDER.index(self._kind)
            self._kind = _KIND_ORDER[(cur_idx + 1) % len(_KIND_ORDER)]
            self._sync_editor_controls()
        elif btn_id == "btn-save":
            self._save_input()
        elif btn_id == "btn-edit":
            self._start_edit_selected()
        elif btn_id == "btn-delete":
            self._delete_selected()
        elif btn_id == "btn-close":
            self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "rule-input":
            self._save_input()

    def on_key(self, event: events.Key) -> None:
        opt_list = self.query_one("#approvals-list", OptionList)
        if opt_list.has_focus:
            if event.key in ("d", "delete", "backspace"):
                event.stop()
                self._delete_selected()
            elif event.key in ("e", "enter"):
                event.stop()
                self._start_edit_selected()

    def action_handle_escape(self) -> None:
        if self._editing is not None:
            self._editing = None
            self.query_one("#rule-input", Input).value = ""
            self.query_one("#approvals-list", OptionList).focus()
            self._set_status("Edit cancelled.")
            return
        self.dismiss(None)
