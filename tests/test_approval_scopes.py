"""Tests for multi-scope approval functionality (once, conversation, project, always)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from textual.widgets import Button

from agent2.app.approval import (
    add_approval_rule,
    get_global_approvals_path,
    get_project_approvals_path,
    is_readonly_shell_command,
    is_tool_approved,
    load_approval_rules,
    load_approved_tools,
    record_approval,
    remove_approval_rule,
    save_approved_tool,
)
from agent2.app.tui.app import Agent2App, TUIReActAgent, restore_agent
from agent2.app.tui.screens.approvals import ApprovalsScreen
from agent2.app.tui.session import SessionManager
from agent2.app.tui.widgets.confirm_modal import ConfirmCard
from agent2.app.tui.widgets.message_list import MessageList
from agent2.llm.base import BaseLLM
from agent2.llm.message import LLMResponse, Message
from agent2.tools.base import tool


class DummyLLM(BaseLLM):
    def __init__(self, responses: list[LLMResponse] | None = None) -> None:
        super().__init__(model="dummy-model")
        self._responses = list(responses or [])
        self._idx = 0

    async def chat(self, messages: list[Message], tools=None) -> LLMResponse:
        if self._idx < len(self._responses):
            res = self._responses[self._idx]
            self._idx += 1
            return res
        return LLMResponse(message=Message.assistant("Done"))


@tool(name="risky_tool", description="A tool that requires approval")
def risky_tool(action: str) -> str:
    return f"Executed {action}"


def test_approval_helper_persistence(tmp_path: Path) -> None:
    # 1. Initially empty
    proj_dir = tmp_path / "project"
    proj_dir.mkdir()
    proj_approvals = proj_dir / ".agent2" / "approvals.json"

    glob_dir = tmp_path / "global"
    glob_dir.mkdir()
    glob_approvals = glob_dir / "approvals.json"

    conv_set: set[str] = set()

    with patch("agent2.app.approval.get_project_approvals_path", return_value=proj_approvals), \
         patch("agent2.app.approval.get_global_approvals_path", return_value=glob_approvals):

        assert not is_tool_approved("risky_tool", conv_set, cwd=proj_dir)

        # 2. approve once: not persisted anywhere
        record_approval("risky_tool", "approve_once", conv_set, cwd=proj_dir)
        assert not is_tool_approved("risky_tool", conv_set, cwd=proj_dir)
        assert not proj_approvals.exists()
        assert not glob_approvals.exists()

        # 3. approve in conversation: only in conv_set
        record_approval("risky_tool", "approve_conversation", conv_set, cwd=proj_dir)
        assert is_tool_approved("risky_tool", conv_set, cwd=proj_dir)
        assert not proj_approvals.exists()
        assert not glob_approvals.exists()

        # 4. Clear conv_set, approve in project
        conv_set.clear()
        assert not is_tool_approved("project_tool", conv_set, cwd=proj_dir)
        record_approval("project_tool", "approve_project", conv_set, cwd=proj_dir)
        assert "project_tool" in conv_set
        assert is_tool_approved("project_tool", conv_set, cwd=proj_dir)
        assert proj_approvals.exists()
        assert "project_tool" in load_approved_tools(proj_approvals)
        assert not glob_approvals.exists()

        # 5. Approve always (global)
        conv_set.clear()
        assert not is_tool_approved("global_tool", conv_set, cwd=proj_dir)
        record_approval("global_tool", "always", conv_set, cwd=proj_dir)
        assert "global_tool" in conv_set
        assert is_tool_approved("global_tool", conv_set, cwd=proj_dir)
        assert glob_approvals.exists()
        assert "global_tool" in load_approved_tools(glob_approvals)


@pytest.mark.asyncio
async def test_tui_agent_approval_scopes_execution(tmp_path: Path) -> None:
    proj_dir = tmp_path / "my_project"
    proj_dir.mkdir()
    proj_approvals = proj_dir / ".agent2" / "approvals.json"
    glob_approvals = tmp_path / "global_approvals.json"

    with patch("agent2.app.approval.get_project_approvals_path", return_value=proj_approvals), \
         patch("agent2.app.approval.get_global_approvals_path", return_value=glob_approvals):

        agent = TUIReActAgent(
            llm=DummyLLM(),
            tools=[risky_tool],
        )

        approval_calls = []

        async def mock_approval(tc):
            approval_calls.append(tc.name)
            return "approve_once"

        agent.approval_callback = mock_approval

        # Call 1: approve once
        class MockTC:
            id = "call_1"
            name = "risky_tool"
            arguments = {"action": "first"}

        results = await agent._execute_tool_calls([MockTC()])
        assert len(approval_calls) == 1
        assert "Executed first" in results[0].tool_result.content

        # Call 2: since it was approve once, it must ask again!
        class MockTC2:
            id = "call_2"
            name = "risky_tool"
            arguments = {"action": "second"}

        results2 = await agent._execute_tool_calls([MockTC2()])
        assert len(approval_calls) == 2  # prompted again!

        # Call 3: approve in conversation
        async def mock_approval_conv(tc):
            approval_calls.append(tc.name)
            return "approve_conversation"

        agent.approval_callback = mock_approval_conv
        await agent._execute_tool_calls([MockTC()])
        assert len(approval_calls) == 3

        # Call 4: should NOT ask approval now
        await agent._execute_tool_calls([MockTC()])
        assert len(approval_calls) == 3  # not called!


@pytest.mark.asyncio
async def test_confirm_card_keyboard_shortcuts_all_scopes() -> None:
    decisions = []

    def on_decision(val: str) -> None:
        decisions.append(val)

    app = Agent2App(agent=TUIReActAgent(llm=DummyLLM(), tools=[risky_tool]))
    async with app.run_test(size=(80, 24)) as pilot:
        messages = pilot.app.screen.query_one("#messages", MessageList)

        # 1. Shortcut '1' -> approve_once
        messages.add_confirm_card("risky_tool", {"action": "test"}, on_decision=on_decision)
        await pilot.pause()
        await pilot.press("1")
        await pilot.pause()
        assert decisions[-1] == "approve_once"

        # 2. Shortcut 'c' -> approve_conversation
        messages.add_confirm_card("risky_tool", {"action": "test"}, on_decision=on_decision)
        await pilot.pause()
        await pilot.press("c")
        await pilot.pause()
        assert decisions[-1] == "approve_conversation"

        # 3. Shortcut 'p' -> approve_project
        messages.add_confirm_card("risky_tool", {"action": "test"}, on_decision=on_decision)
        await pilot.pause()
        await pilot.press("p")
        await pilot.pause()
        assert decisions[-1] == "approve_project"

        # 4. Shortcut 'a' -> always
        messages.add_confirm_card("risky_tool", {"action": "test"}, on_decision=on_decision)
        await pilot.pause()
        await pilot.press("a")
        await pilot.pause()
        assert decisions[-1] == "always"

        # 5. Shortcut 'escape' -> reject
        messages.add_confirm_card("risky_tool", {"action": "test"}, on_decision=on_decision)
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert decisions[-1] == "reject"


def test_agent_auto_approved_restoration(tmp_path: Path) -> None:
    sm = SessionManager(session_dir=tmp_path / "sessions", log_dir=tmp_path / "logs")
    agent = TUIReActAgent(llm=DummyLLM(), tools=[risky_tool])
    agent._auto_approved = {"tool_a", "tool_b"}

    data = agent.to_dict()
    assert "auto_approved" in data["extra"]
    assert set(data["extra"]["auto_approved"]) == {"tool_a", "tool_b"}

    sm.save("sess_test", data, title="Test Session")

    # Restore into fresh agent
    new_agent = TUIReActAgent(llm=DummyLLM(), tools=[risky_tool])
    assert new_agent._auto_approved == set()

    restore_agent(new_agent, sm, "sess_test")
    assert new_agent._auto_approved == {"tool_a", "tool_b"}


def test_readonly_shell_commands_auto_approved() -> None:
    # Common read-only commands and safe read-only pipelines
    assert is_readonly_shell_command("ls")
    assert is_readonly_shell_command("ls -la /tmp")
    assert is_readonly_shell_command("env")
    assert is_readonly_shell_command("ps")
    assert is_readonly_shell_command("ps aux | grep python")
    assert is_readonly_shell_command("/bin/ls -la")

    # Unsafe commands, redirections, chaining, and command substitutions must NOT pass
    assert not is_readonly_shell_command("")
    assert not is_readonly_shell_command("rm -rf /tmp/foo")
    assert not is_readonly_shell_command("ls; rm -rf /")
    assert not is_readonly_shell_command("ls && rm -rf /")
    assert not is_readonly_shell_command("ls || rm -rf /")
    assert not is_readonly_shell_command("ls > /tmp/out.txt")
    assert not is_readonly_shell_command("env | sh")
    assert not is_readonly_shell_command("echo $(rm -rf /)")
    assert not is_readonly_shell_command("echo `whoami`")
    assert not is_readonly_shell_command("ls\nrm -rf /")


def test_shell_prefix_and_path_whitelist_rules(tmp_path: Path) -> None:
    proj_dir = tmp_path / "project"
    (proj_dir / ".agent2").mkdir(parents=True)
    (proj_dir / "src").mkdir()
    proj_approvals = proj_dir / ".agent2" / "approvals.json"
    glob_approvals = tmp_path / "global_approvals.json"

    with patch("agent2.app.approval.get_project_approvals_path", return_value=proj_approvals), \
         patch("agent2.app.approval.get_global_approvals_path", return_value=glob_approvals), \
         patch("agent2.app.approval.find_project_root", return_value=proj_dir):

        # Built-in read-only shell commands auto-approved without any persisted rule
        assert is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "ls -la"})
        assert is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "env"})
        assert is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "ps aux"})
        assert not is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "git status"})

        # Add shell prefix rule
        assert add_approval_rule(proj_approvals, "shell_prefix", "git status")
        assert is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "git status"})
        assert is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "git status -s"})
        assert not is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "git statusfoo"})
        assert not is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "git status && rm -rf /"})
        assert not is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "git push"})

        # Add path prefix rule
        assert not is_tool_approved("file_write", set(), cwd=proj_dir, arguments={"path": "src/app.py"})
        assert add_approval_rule(proj_approvals, "path_prefix", "src/")
        assert is_tool_approved("file_write", set(), cwd=proj_dir, arguments={"path": "src/app.py"})
        assert is_tool_approved("file_write", set(), cwd=proj_dir, arguments={"path": str(proj_dir / "src" / "sub" / "a.py")})
        # Traversal outside src/ and sibling dirs must NOT match
        assert not is_tool_approved("file_write", set(), cwd=proj_dir, arguments={"path": "src/../secret.txt"})
        assert not is_tool_approved("file_write", set(), cwd=proj_dir, arguments={"path": "src2/app.py"})

        # Saving a tool approval preserves shell_prefixes & path_prefixes
        save_approved_tool(proj_approvals, "custom_tool")
        rules = load_approval_rules(proj_approvals)
        assert "custom_tool" in rules.approved_tools
        assert "git status" in rules.shell_prefixes
        assert "src/" in rules.path_prefixes

        # Removing rules works
        assert remove_approval_rule(proj_approvals, "shell_prefix", "git status")
        assert not is_tool_approved("shell_exec", set(), cwd=proj_dir, arguments={"command": "git status"})


@pytest.mark.asyncio
async def test_tui_agent_auto_approves_readonly_shell_and_whitelists(tmp_path: Path) -> None:
    proj_dir = tmp_path / "project"
    (proj_dir / ".agent2").mkdir(parents=True)
    proj_approvals = proj_dir / ".agent2" / "approvals.json"
    glob_approvals = tmp_path / "global_approvals.json"

    @tool(name="shell_exec", description="mock shell")
    def mock_shell_exec(command: str) -> str:
        return f"ran: {command}"

    @tool(name="file_write", description="mock file_write")
    def mock_file_write(path: str, content: str) -> str:
        return f"wrote: {path}"

    add_approval_rule(proj_approvals, "shell_prefix", "pytest")
    add_approval_rule(proj_approvals, "path_prefix", "allowed/")

    with patch("agent2.app.approval.get_project_approvals_path", return_value=proj_approvals), \
         patch("agent2.app.approval.get_global_approvals_path", return_value=glob_approvals), \
         patch("agent2.app.approval.find_project_root", return_value=proj_dir), \
         patch("pathlib.Path.cwd", return_value=proj_dir):

        agent = TUIReActAgent(llm=DummyLLM(), tools=[mock_shell_exec, mock_file_write])
        prompted: list[tuple[str, dict]] = []

        async def mock_approval(tc):
            prompted.append((tc.name, tc.arguments))
            return "reject"

        agent.approval_callback = mock_approval

        def make_tc(tc_id: str, name: str, args: dict):
            class _TC:
                id = tc_id
            _TC.name = name
            _TC.arguments = args
            return _TC()

        # 1. Read-only shell commands & whitelisted prefix & whitelisted path -> no prompt!
        res = await agent._execute_tool_calls([
            make_tc("1", "shell_exec", {"command": "ls -la"}),
            make_tc("2", "shell_exec", {"command": "env"}),
            make_tc("3", "shell_exec", {"command": "ps"}),
            make_tc("4", "shell_exec", {"command": "pytest -q"}),
            make_tc("5", "file_write", {"path": "allowed/out.txt", "content": "hi"}),
        ])
        assert prompted == []
        assert all(not m.tool_result.is_error for m in res)

        # 2. Non-whitelisted command & path -> must prompt!
        res2 = await agent._execute_tool_calls([
            make_tc("6", "shell_exec", {"command": "rm -rf /tmp/nope"}),
            make_tc("7", "file_write", {"path": "blocked/out.txt", "content": "no"}),
        ])
        assert len(prompted) == 2
        assert all(m.tool_result.is_error for m in res2)


@pytest.mark.asyncio
async def test_approvals_screen_view_add_edit_delete(tmp_path: Path) -> None:
    proj_dir = tmp_path / "project"
    (proj_dir / ".agent2").mkdir(parents=True)
    proj_approvals = proj_dir / ".agent2" / "approvals.json"
    glob_approvals = tmp_path / "global_approvals.json"
    save_approved_tool(proj_approvals, "risky_tool")

    with patch("agent2.app.approval.get_project_approvals_path", return_value=proj_approvals), \
         patch("agent2.app.approval.get_global_approvals_path", return_value=glob_approvals), \
         patch("agent2.app.tui.screens.approvals.get_project_approvals_path", return_value=proj_approvals), \
         patch("agent2.app.tui.screens.approvals.get_global_approvals_path", return_value=glob_approvals):

        agent = TUIReActAgent(llm=DummyLLM(), tools=[risky_tool])
        agent._auto_approved.add("risky_tool")
        app = Agent2App(agent=agent)

        async with app.run_test(size=(100, 32)) as pilot:
            screen = ApprovalsScreen(cwd=proj_dir, on_tool_removed=agent._auto_approved.discard)
            app.push_screen(screen)
            await pilot.pause()

            # 1. Existing rule is loaded
            assert ("project", "tool", "risky_tool") in screen._entries

            # 2. Add a shell_prefix rule via input + Save button
            rule_input = screen.query_one("#rule-input")
            rule_input.value = "uv run pytest"
            await pilot.click("#btn-save")
            await pilot.pause()
            assert "uv run pytest" in load_approval_rules(proj_approvals).shell_prefixes

            # 3. Edit the highlighted rule (risky_tool -> updated_tool)
            opt_list = screen.query_one("#approvals-list")
            opt_list.highlighted = 0
            await pilot.click("#btn-edit")
            await pilot.pause()
            assert screen._editing == ("project", "tool", "risky_tool")
            rule_input.value = "updated_tool"
            await pilot.click("#btn-save")
            await pilot.pause()
            rules = load_approval_rules(proj_approvals)
            assert "risky_tool" not in rules.approved_tools
            assert "updated_tool" in rules.approved_tools
            assert "risky_tool" not in agent._auto_approved

            # 4. Delete the highlighted rule
            opt_list.highlighted = 0
            await pilot.click("#btn-delete")
            await pilot.pause()
            assert "updated_tool" not in load_approval_rules(proj_approvals).approved_tools

            # 5. Close with Escape
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ApprovalsScreen)


