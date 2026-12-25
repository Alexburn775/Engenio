import shlex
import tomllib
from pathlib import Path

import pytest

from engenio.doc import critic, journal
from engenio.tools import codex_adapter as adapter

PLUGIN = Path(__file__).resolve().parents[3] / "plugin"
SOURCE = "/<session-flags>/config.toml"


def test_session_config_uses_only_its_own_trusted_hooks(tmp_path):
    session = tmp_path / "сеанс с 'кавычкой'"
    session.mkdir()
    handshake = session / "handshake.json"
    flags, commands = adapter._args(handshake, PLUGIN)
    config = tomllib.loads("\n".join(flags[1::2]))
    expected = config["mcp_servers"]["engenio_window"]
    assert expected["env"] == {"ENGENIO_HANDSHAKE": str(handshake)}
    assert expected["tool_timeout_sec"] == 1860
    assert expected["args"][:2] == ["-I", "-m"]
    assert config["hooks"]["PreToolUse"][0]["hooks"][0]["onFailure"] == "block"
    for role, settings in config["agents"].items():
        profile = tomllib.loads(Path(settings["config_file"]).read_text(encoding="utf-8"))
        assert profile["name"] == role
        assert profile["features"]["shell_tool"] is False

    entries = [{
        "eventName": event[0].lower() + event[1:], "command": command,
        "key": f"{SOURCE}:{event}:0:0", "source": "sessionFlags", "sourcePath": SOURCE,
        "enabled": True, "currentHash": "sha256:" + str(i) * 64,
    } for i, (event, command) in enumerate(commands.items())]
    entries.append({**entries[0], "source": "user", "key": "/test/hooks.json:session_start:0:0"})
    approved = tomllib.loads(adapter._trust(entries, commands))["hooks"]["state"]
    assert len(approved) == len(commands)
    assert all(key.startswith(SOURCE) for key in approved)
    assert shlex.split(commands["Stop"])[-2:] == [str(handshake), str(PLUGIN)]
    assert shlex.split(commands["Stop"])[1:3] == ["-I", "-m"]
    entries[0]["enabled"] = False
    with pytest.raises(RuntimeError, match="SessionStart"):
        adapter._trust(entries, commands)


def test_startup_and_compaction_include_skill_and_latest_journal(cube):
    journal.add(cube, "решение", "Сводка для сеанса Codex")
    for source in ("startup", "resume", "compact"):
        hook = adapter._hook("brief", {"cwd": str(cube), "source": source}, cube.resolve(), PLUGIN)
        context = hook["hookSpecificOutput"]["additionalContext"]
        assert "Правила, за нарушение которых платят печатью" in context
        assert "Сводка для сеанса Codex" in context and "engenio_critic" in context
    assert adapter._hook("brief", {"cwd": str(cube.parent)}, cube.resolve(), PLUGIN) is None


def test_codex_gate_reuses_the_two_critic_rounds(cube):
    root = cube.resolve()

    def hook(action, **data):
        return adapter._hook(action, {"cwd": str(root), **data}, root, PLUGIN)

    hook("prompt", prompt="Подготовь и выгрузи")
    assert hook("stop") is None
    out = root / "output"
    out.mkdir(exist_ok=True)
    (out / "part.stl").write_text("печать", encoding="utf-8")
    first = hook("stop")
    assert first["decision"] == "block"
    assert "engenio_critic" in first["reason"]
    critic.record(root, "доработать", ["нужен замер"])
    hook("prompt", prompt=first["reason"])
    hook("prompt", prompt="готово", agent_id="auditor-subagent")
    assert critic.load_state(root)["task"]["reviews"] == 1

    part = next((root / "parts").glob("*.py"))
    part.write_text(part.read_text(encoding="utf-8") + "\n# новая редакция\n", encoding="utf-8")
    assert "нужен замер" in hook("stop")["reason"]
    critic.record(root, "доработать", ["ещё одна проверка"])
    part.write_text(part.read_text(encoding="utf-8") + "\n# ещё одна редакция\n", encoding="utf-8")
    assert hook("stop") is None


def test_audit_command_loads_shared_workflow_without_spending_a_critic_round(cube):
    user = {"cwd": str(cube), "prompt": "Аудит Engenio: печатность"}
    assert adapter._hook("prompt", {**user, "prompt": "Расскажи про аудит Engenio"}, cube, PLUGIN) is None
    result = adapter._hook("prompt", user, cube, PLUGIN)["hookSpecificOutput"]
    assert result["hookEventName"] == "UserPromptSubmit"
    assert "печатность" in result["additionalContext"] and "engenio_auditor" in result["additionalContext"]
    assert "перепроверьте САМИ" in result["additionalContext"]
    assert critic.load_state(cube)["task"]["reviews"] == 0


@pytest.mark.parametrize("role, tool, allowed", [
    ("engenio_critic", "mcp__engenio_window__critic_verdict", True),
    ("engenio_critic", "mcp__engenio_window__project_brief", True),
    ("engenio_critic", "mcp__engenio_window__param_set", False),
    ("engenio_auditor", "mcp__engenio_window__critic_verdict", False),
    ("engenio_auditor", "mcp__engenio_window__script_run", False),
    ("engenio_auditor", "mcp__engenio_window__check_run", True),
    ("engenio_auditor", "mcp__other__check_run", False),
    ("engenio_auditor", "apply_patch", False),
    (None, "apply_patch", True),
])
def test_reviewer_guard_limits_mcp_and_project_scope(cube, role, tool, allowed):
    data = {"agent_type": role, "tool_name": tool, "tool_input": {"project": str(cube)}}
    assert (adapter._hook("guard", data, cube.resolve(), PLUGIN) is None) == allowed
    if role:
        data["tool_input"]["project"] = str(cube.parent)
        assert adapter._hook("guard", data, cube.resolve(), PLUGIN)["decision"] == "block"


@pytest.mark.parametrize("tool, target, allowed", [
    ("collaborationsend_message", "/root", True),
    ("collaborationsend_message", "/root/another", False),
    ("collaborationfollowup_task", "/root", False),
])
def test_reviewers_can_send_a_result_only_to_the_root_agent(cube, tool, target, allowed):
    data = {"agent_type": "engenio_critic", "tool_name": tool,
            "tool_input": {"target": target, "message": "результат проверки"}}
    assert (adapter._hook("guard", data, cube.resolve(), PLUGIN) is None) == allowed


@pytest.mark.parametrize("tool, arguments, allowed", [
    ("collaborationspawn_agent", {"agent_type": "engenio_critic"}, False),
    ("collaborationspawn_agent", {"agent_type": "engenio_auditor", "fork_turns": "none"}, True),
    ("collaborationspawn_agent", {"agent_type": "default", "fork_turns": "all"}, True),
    ("spawn_agent", {"agent_type": "engenio_critic", "fork_context": True}, False),
    ("spawn_agent", {"agent_type": "engenio_critic"}, True),
])
def test_reviewer_starts_without_the_parent_conversation(cube, tool, arguments, allowed):
    result = adapter._hook("guard", {"tool_name": tool, "tool_input": arguments}, cube.resolve(), PLUGIN)
    assert (result is None) == allowed
