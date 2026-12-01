"""The configuration text that connects an agent application: it parses and holds one command."""

from __future__ import annotations

import datetime
import importlib.metadata
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from wdva.errors import MissingDependencyError, WDVAError
from wdva.gate import brand, hostconfig
from wdva.gate.hostconfig import (
    INSTALL_LINE,
    KNOWN_HOSTS,
    REPOSITORY,
    check_client_name,
    host_command,
    install_line,
    known_host,
    missing_sdk_error,
    render,
    render_text,
    sdk_status,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the gate does not run on Windows yet"
)

# The product's name comes from one place; the tests take it from there too.
PRODUCT, SLUG = brand.PRODUCT, brand.SLUG

LOCAL = [
    "claude-desktop",
    "claude-code",
    "chatgpt-desktop",
    "codex",
    "grok-build",
    "openclaw",
    "generic",
]
WEB_ONLY = ["chatgpt-web", "claude-web", "grok-web", "grok-bot"]
# The day each form was read on its maker's pages. Grok Build was read later than the rest,
# and the page about Grok Bot again when what is said of it was corrected.
READ = {
    **dict.fromkeys(LOCAL + WEB_ONLY, "2026-11-12"),
    "grok-build": "2026-11-14",
    "grok-bot": "2026-11-15",
}

# A store path with everything a configuration format has to escape.
AWKWARD = "/srv/my vault/café \"q\" 'a' \\b $HOME `id` #x {y} 日本\ttab"
PLAIN = "/srv/my vault/café"

GOOD_NAMES = ["a", "claude-desktop", "lm-studio", "x9-", "a" * 32, "a-1-b"]
BAD_NAMES = [
    "",
    "A",
    "Claude",
    "1abc",
    "-abc",
    "a_b",
    "a b",
    "a.b",
    "a" * 33,
    "äb",
    "abc\n",
    "abc\nx",
    "a;rm -rf",
    'a"b',
    "$(id)",
]


def expected_command(client: str, store: str) -> list[str]:
    return [
        sys.executable,
        "-I",
        "-X",
        "utf8",
        "-m",
        "wdva",
        "gate",
        "mcp",
        "--client",
        client,
        "--store",
        store,
    ]


def json5_to_json(text: str) -> str:
    """The OpenClaw block as JSON: quote its bare keys and put the outer braces around it."""
    quoted = re.sub(r"(?m)^(\s*)(mcp|servers|command|args):", r'\1"\2":', text)
    return "{" + quoted + "}"


def commands_in(config: hostconfig.HostConfig) -> list[list[str]]:
    """The command each block holds, read back the way its format is read."""
    found = []
    for block in config.blocks:
        if block.language == "json":
            data = json.loads(block.text)
            assert list(data) == ["mcpServers"]
            assert list(data["mcpServers"]) == [SLUG]
            entry = data["mcpServers"][SLUG]
            assert sorted(entry) == ["args", "command"]
            found.append([entry["command"], *entry["args"]])
        elif block.language == "json5":
            data = json.loads(json5_to_json(block.text))
            assert list(data) == ["mcp"]
            assert list(data["mcp"]) == ["servers"]
            assert list(data["mcp"]["servers"]) == [SLUG]
            entry = data["mcp"]["servers"][SLUG]
            assert sorted(entry) == ["args", "command"]
            found.append([entry["command"], *entry["args"]])
        elif block.language == "toml":
            if sys.version_info < (3, 11):
                continue  # no TOML reader in the standard library before 3.11
            import tomllib

            data = tomllib.loads(block.text)
            assert list(data) == ["mcp_servers"]
            assert list(data["mcp_servers"]) == [SLUG]
            entry = data["mcp_servers"][SLUG]
            assert sorted(entry) == ["args", "command"]
            found.append([entry["command"], *entry["args"]])
        else:
            assert block.language == "shell"
            assert "\n" not in block.text or "'" in block.text
            words = shlex.split(block.text)
            if "--" in words:
                separator = words.index("--")
                assert words[:separator] in (
                    [
                        "claude",
                        "mcp",
                        "add",
                        "--transport",
                        "stdio",
                        "--scope",
                        "user",
                        SLUG,
                    ],
                    ["codex", "mcp", "add", SLUG],
                    ["grok", "mcp", "add", SLUG],
                )
                words = words[separator + 1 :]
            found.append(words)
    return found


# -- the applications -----------------------------------------------------------


def test_known_hosts_are_data_with_source_and_date() -> None:
    assert [entry.id for entry in KNOWN_HOSTS] == LOCAL + WEB_ONLY
    for entry in KNOWN_HOSTS:
        assert entry.label
        assert entry.source.startswith("https://")
        assert datetime.date.fromisoformat(entry.read) == datetime.date.fromisoformat(
            READ[entry.id]
        )
        assert entry.local_program is (entry.id in LOCAL)
        assert entry.hosted is True  # the careful suggestion: the owner says otherwise
        if entry.name:
            assert check_client_name(entry.name) == entry.name
        assert known_host(entry.id) is entry
        assert entry.as_dict() == {
            "id": entry.id,
            "label": entry.label,
            "name": entry.name,
            "destination": entry.destination,
            "hosted": True,
            "local_program": entry.local_program,
        }
    by_id = {entry.id: entry for entry in KNOWN_HOSTS}
    assert by_id["claude-desktop"].as_dict() == {
        "id": "claude-desktop",
        "label": "Claude Desktop",
        "name": "claude-desktop",
        "destination": "Anthropic",
        "hosted": True,
        "local_program": True,
    }
    # The ChatGPT desktop app and Codex are two entries: who has only the former has no
    # `codex` command to run.
    assert len(KNOWN_HOSTS) == 11
    assert by_id["chatgpt-desktop"].as_dict() == {
        "id": "chatgpt-desktop",
        "label": "ChatGPT desktop app",
        "name": "chatgpt-desktop",
        "destination": "OpenAI",
        "hosted": True,
        "local_program": True,
    }
    assert (by_id["codex"].label, by_id["codex"].name, by_id["codex"].destination) == (
        "Codex",
        "codex",
        "OpenAI",
    )
    # Grok Build, xAI's program for this computer, follows Codex in the list.
    grok = by_id["grok-build"]
    assert grok == hostconfig.KnownHost(
        id="grok-build",
        label="Grok Build",
        name="grok-build",
        destination="xAI",
        hosted=True,
        local_program=True,
        source="https://docs.x.ai/build/features/mcp-servers",
        read="2026-11-14",
    )
    assert KNOWN_HOSTS.index(grok) == KNOWN_HOSTS.index(by_id["codex"]) + 1
    assert (by_id["generic"].name, by_id["generic"].destination) == ("", "")
    assert [by_id[name].name for name in WEB_ONLY] == ["", "", "", ""]
    assert [by_id[name].destination for name in WEB_ONLY] == ["OpenAI", "Anthropic", "xAI", "xAI"]


def test_an_unknown_application_is_refused() -> None:
    for host in ("cursor", "", "Claude-Desktop", "claude-desktop ", "x" * 500):
        with pytest.raises(
            ValueError, match=f"not an application {re.escape(brand.PRODUCT)} knows"
        ) as raised:
            render(host, client="my-app", store=PLAIN)
        assert len(str(raised.value)) < 300
        with pytest.raises(ValueError, match="choose from claude-desktop"):
            render_text(host, client="my-app", store=PLAIN)


# -- the command ----------------------------------------------------------------


def test_the_command_is_the_fixed_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert host_command("claude-desktop", PLAIN) == expected_command("claude-desktop", PLAIN)
    assert host_command("a", Path(AWKWARD)) == expected_command("a", AWKWARD)

    # A relative store is made absolute: the application starts the command somewhere else.
    monkeypatch.chdir(tmp_path)
    assert host_command("a", "my store")[-1] == str(tmp_path / "my store")
    assert host_command("a", Path("stores") / ".." / "s")[-1] == str(tmp_path / "s")

    # No store named: the one the gate would use itself.
    monkeypatch.setenv("WDVA_GATE_STORE", str(tmp_path / "from-environment"))
    assert host_command("a", None)[-1] == str(tmp_path / "from-environment")


def test_the_interpreter_is_named_as_it_was_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Inside a virtual environment sys.executable is a link to the base interpreter.
    # Following it would leave the environment that holds the package.
    link = tmp_path / "venv with space" / "bin" / "python"
    link.parent.mkdir(parents=True)
    os.symlink(sys.executable, link)
    monkeypatch.setattr(sys, "executable", str(link))

    command = host_command("a", PLAIN)

    assert command[0] == str(link)
    assert command[0] != os.path.realpath(link)
    for host in LOCAL:
        for parsed in commands_in(render(host, client="a", store=PLAIN)):
            assert parsed[0] == str(link)


def test_no_command_without_an_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "executable", "")
    with pytest.raises(WDVAError, match="interpreter"):
        host_command("a", PLAIN)


def test_a_path_that_is_not_text_is_refused() -> None:
    not_text = os.fsdecode(b"/srv/vault-\xff")
    with pytest.raises(ValueError, match="configuration file"):
        host_command("a", not_text)
    with pytest.raises(ValueError, match="configuration file"):
        render("codex", client="a", store=not_text)


# -- the snippets -----------------------------------------------------------------


@pytest.mark.parametrize("store", [PLAIN, AWKWARD], ids=["space-and-accent", "awkward"])
@pytest.mark.parametrize("host", LOCAL)
def test_every_snippet_parses_to_the_command(host: str, store: str) -> None:
    config = render(host, client="my-app", store=store)
    command = expected_command("my-app", store)

    assert config.command == tuple(command) == tuple(host_command("my-app", store))
    assert config.local_program is True
    assert config.explanation is None
    assert config.blocks
    parsed = commands_in(config)
    readable = [block for block in config.blocks if block.language != "toml"]
    assert len(parsed) >= len(readable)
    for found in parsed:
        assert found == command
        assert found[-1] == store  # the space and the accent came through untouched


def test_each_application_gets_its_documented_shapes() -> None:
    shapes = {
        host: [
            (block.language, block.where) for block in render(host, client="a", store=PLAIN).blocks
        ]
        for host in LOCAL
    }
    assert shapes == {
        "claude-desktop": [
            (
                "json",
                (
                    "~/Library/Application Support/Claude/claude_desktop_config.json",
                    "~/.config/Claude/claude_desktop_config.json",
                    "%APPDATA%\\Claude\\claude_desktop_config.json",
                ),
            )
        ],
        "claude-code": [("shell", ()), ("json", (".mcp.json",))],
        "chatgpt-desktop": [("toml", ("~/.codex/config.toml",))],
        "codex": [("shell", ()), ("toml", ("~/.codex/config.toml",))],
        "grok-build": [("toml", ("~/.grok/config.toml",)), ("shell", ())],
        "openclaw": [("json5", ("~/.openclaw/openclaw.json",))],
        "generic": [("json", ()), ("shell", ())],
    }
    claude_code = render("claude-code", client="a", store=PLAIN).blocks[0].text
    assert claude_code.startswith(f"claude mcp add --transport stdio --scope user {SLUG} -- ")
    codex = render("codex", client="a", store=PLAIN)
    assert codex.blocks[0].text.startswith(f"codex mcp add {SLUG} -- ")
    assert codex.blocks[1].text.startswith(f"[mcp_servers.{SLUG}]\ncommand = ")
    assert any(
        "~/.grok/config.toml" in note and "ChatGPT desktop app" in note for note in codex.notes
    )
    assert codex.notes[0] == "Use one of the two, not both."
    assert [block.title for block in codex.blocks] == [
        "Run this in a terminal",
        "Or add this to ~/.codex/config.toml",
    ]
    # The ChatGPT desktop app gets the file alone: the same text, and no command to run.
    chatgpt = render("chatgpt-desktop", client="a", store=PLAIN)
    (only,) = chatgpt.blocks
    assert (only.title, only.text) == ("Add this to ~/.codex/config.toml", codex.blocks[1].text)
    assert chatgpt.notes[0] == (
        "The ChatGPT desktop app reads the same file as Codex, according to OpenAI's documentation."
    )
    assert len(chatgpt.notes) == 2
    assert chatgpt.source in chatgpt.notes[-1]
    # Grok Build takes the lines of Codex in a file of its own, or a command of its own.
    grok = render("grok-build", client="a", store=PLAIN)
    assert [block.title for block in grok.blocks] == [
        "Add this to ~/.grok/config.toml",
        "Or run this in a terminal",
    ]
    assert grok.blocks[0].text == codex.blocks[1].text
    assert grok.blocks[1].text.startswith(f"grok mcp add {SLUG} -- ")
    assert shlex.split(grok.blocks[1].text)[5:] == expected_command("a", PLAIN)
    assert grok.notes[0] == "Use one of the two, not both."
    assert len(grok.notes) == 2
    assert grok.notes[-1] == (
        "This form follows xAI's documentation (https://docs.x.ai/build/features/mcp-servers) "
        "as read on 2026-11-14. It has not been tried with the application itself."
    )
    desktop = render("claude-desktop", client="a", store=PLAIN)
    assert "Quit and restart Claude Desktop afterwards." in desktop.notes
    assert (
        render("openclaw", client="a", store=PLAIN)
        .blocks[0]
        .text.startswith("mcp: {\n  servers: {")
    )


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib is new in Python 3.11")
@pytest.mark.parametrize(
    "value",
    [
        "",
        "plain",
        'quote " and backslash \\',
        "\\\\server\\share",
        "tab\tnewline\nreturn\rbell\x07delete\x7fescape\x1b",
        "café 日本 \U0001f512",
        "# not a comment",
        '"""',
        "'''",
        "\\u0041 stays six characters",
    ],
)
def test_toml_strings_come_back_unchanged(value: str) -> None:
    import tomllib

    text = f"value = {hostconfig._toml_string(value)}\n"
    assert "\n" not in text[:-1]
    assert tomllib.loads(text) == {"value": value}


def test_the_text_for_a_terminal_holds_every_block_and_its_source() -> None:
    for host in LOCAL:
        config = render(host, client="my-app", store=AWKWARD)
        text = render_text(host, client="my-app", store=AWKWARD)
        assert text.splitlines()[0] == config.label
        assert not text.endswith("\n")
        for block in config.blocks:
            assert f"{block.title}:\n\n{block.text}" in text
            for place in block.where:
                assert f"  {place}" in text
        assert config.source in text
        assert config.read == READ[host]
        assert READ[host] in text
        assert "has not been tried with the application itself" in " ".join(text.split())
        assert config.source in config.notes[-1]


def test_the_text_says_when_the_server_cannot_run_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    ready = {"sdk": True, "version": "2.3.0", "python": True, "message": None}
    monkeypatch.setattr(hostconfig, "sdk_status", lambda: ready)
    complete = render_text("codex", client="my-app", store=PLAIN)
    assert "Before an application can use this" not in complete

    for message in (hostconfig.PYTHON_MESSAGE, str(missing_sdk_error())):
        not_ready = {"sdk": False, "version": None, "python": False, "message": message}
        monkeypatch.setattr(hostconfig, "sdk_status", lambda value=not_ready: value)
        text = render_text("codex", client="my-app", store=PLAIN)
        assert text == f"{complete}\n\nBefore an application can use this: {message}"
        # A product that takes no configuration needs nothing installed.
        assert "Before an application" not in render_text("grok-web", client="a", store=PLAIN)


def test_the_values_for_an_interface_have_the_agreed_shape() -> None:
    for host in LOCAL + WEB_ONLY:
        config = render(host, client="my-app", store=AWKWARD)
        data = config.as_dict()
        assert json.loads(json.dumps(data)) == data
        assert list(data) == [
            "host",
            "label",
            "local_program",
            "blocks",
            "notes",
            "explanation",
            "platform",
            "plain_note",
            "after",
        ]
        assert data["host"] == host
        assert data["label"] == known_host(host).label
        assert data["local_program"] is (host in LOCAL)
        assert all(isinstance(note, str) and note for note in data["notes"])
        for block in data["blocks"]:
            assert list(block) == ["title", "language", "text", "where", "where_here", "inner"]
            assert block["language"] in ("json", "json5", "toml", "shell")
            assert isinstance(block["where"], list)
            assert block["where_here"] is None or isinstance(block["where_here"], str)
            assert (block["inner"] is not None) is (block["language"] == "json")
        assert (data["explanation"] is None) is (host in LOCAL)
        assert bool(data["blocks"]) is (host in LOCAL)
        assert data["platform"] in ("macos", "linux")
        # What is said to a person who connects it; a product that cannot be connected has none.
        assert (data["plain_note"] is not None) is (host in LOCAL)
        assert (data["after"] is not None) is (host in LOCAL)
        if host in LOCAL:
            assert list(data["after"]) == ["title", "text", "desktop"]


# -- what a person who connects an application is told beside the text ---------------------


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home directory that belongs to the test, which does not exist: nothing is read here."""
    place = tmp_path / "home"
    monkeypatch.setenv("HOME", str(place))
    for variable in ("XDG_CONFIG_HOME", "GROK_HOME", "CODEX_HOME"):
        monkeypatch.delenv(variable, raising=False)
    return place


def test_the_plain_note_names_no_page_and_the_note_with_the_address_stays() -> None:
    for host in LOCAL:
        config = render(host, client="my-app", store=PLAIN)
        note = config.plain_note
        assert note is not None
        assert "://" not in note
        assert "http" not in note
        assert "Model Context Protocol" not in note
        assert "MCP" not in note
        if host == "generic":
            assert note == (
                "This follows the form most apps of this kind read. It has not been tried "
                "with your app."
            )
        else:
            assert note == (
                f"This follows the published instructions for {config.label}, as read on "
                f"{READ[host]}. It has not been tried with {config.label} itself."
            )
        # The sheet that shows the source keeps its note, with the address.
        assert config.source in config.notes[-1]
        assert note not in config.notes
    for host in WEB_ONLY:
        config = render(host, client="my-app", store=PLAIN)
        assert (config.plain_note, config.after) == (None, None)


def test_which_applications_are_desktop_apps_is_said_in_one_word() -> None:
    # The word a page needs to choose between "quit it and open it again" and "start a new
    # session": the same one the text to copy carries, for every application that has a form.
    for host in LOCAL:
        after = render(host, client="a", store=PLAIN).after
        assert after is not None
        assert hostconfig.desktop_app(host) is after["desktop"]
    assert [host for host in LOCAL if hostconfig.desktop_app(host)] == [
        "claude-desktop",
        "chatgpt-desktop",
    ]
    # A product that cannot be connected, and a name that is none, are no desktop app.
    for host in (*WEB_ONLY, "netscape", "", "Claude-Desktop"):
        assert hostconfig.desktop_app(host) is False


def test_what_to_do_in_the_application_afterwards_is_said_for_each() -> None:
    told = {host: render(host, client="a", store=PLAIN).after for host in LOCAL}
    assert told == {
        "claude-desktop": {
            "title": "Quit Claude Desktop, open it again, and paste the question into a new chat",
            "text": "It reads its settings when it starts.",
            "desktop": True,
        },
        "claude-code": {
            "title": "Start a new Claude Code session and paste the question",
            "text": "A session reads its settings when it starts.",
            "desktop": False,
        },
        "chatgpt-desktop": {
            "title": (
                "Quit the ChatGPT desktop app, open it again, and paste the question into a "
                "new chat"
            ),
            "text": "It reads its settings when it starts.",
            "desktop": True,
        },
        "codex": {
            "title": "Start a new Codex session and paste the question",
            "text": "A session reads its settings when it starts.",
            "desktop": False,
        },
        "grok-build": {
            "title": "Start a new Grok Build session and paste the question",
            "text": "A session reads its settings when it starts.",
            "desktop": False,
        },
        "openclaw": {
            "title": "Restart OpenClaw and paste the question",
            "text": "It reads its settings when it starts.",
            "desktop": False,
        },
        "generic": {
            "title": "Restart the app and paste the question",
            "text": "Most apps read their settings when they start.",
            "desktop": False,
        },
    }


@pytest.mark.parametrize("store", [PLAIN, AWKWARD], ids=["space-and-accent", "awkward"])
def test_the_pieces_for_a_file_with_other_settings_hold_the_same_entry(store: str) -> None:
    command = expected_command("my-app", store)
    seen = 0
    for host in LOCAL:
        for block in render(host, client="my-app", store=store).blocks:
            if block.language != "json":
                assert block.inner is None
                continue
            seen += 1
            assert block.inner is not None
            assert list(block.inner) == ["entry", "section"]
            whole = json.loads(block.text)
            # Each piece is the text of the block without the braces around it: put between
            # braces it parses, and holds the one command.
            entry = json.loads("{" + block.inner["entry"] + "}")
            assert entry == whole["mcpServers"]
            assert entry == {SLUG: {"command": command[0], "args": command[1:]}}
            assert json.loads("{" + block.inner["section"] + "}") == whole
            assert block.inner["entry"].startswith(f'"{SLUG}": {{\n  "command": ')
            assert block.inner["section"].startswith(f'"mcpServers": {{\n  "{SLUG}": {{\n')
            for piece in block.inner.values():
                assert piece == piece.strip()
                assert not piece.endswith(",")
                assert piece in block.text.replace("\n  ", "\n") or piece in block.text.replace(
                    "\n    ", "\n"
                )
    assert seen == 3  # Claude Desktop, Claude Code's project file, and the form most apps read


def test_one_place_is_the_place_on_this_computer(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def place(platform: str) -> str | None:
        block = render("claude-desktop", client="a", store=PLAIN, platform=platform).blocks[0]
        return block.where_here

    mac = "~/Library/Application Support/Claude/claude_desktop_config.json"
    linux = "~/.config/Claude/claude_desktop_config.json"
    where = render("claude-desktop", client="a", store=PLAIN).blocks[0].where
    assert where[:2] == (mac, linux)
    assert (place("macos"), place("linux")) == (mac, linux)
    # Outside macOS the folder follows XDG_CONFIG_HOME when that names an absolute path.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "settings of mine"))
    assert place("linux") == "~/settings of mine/Claude/claude_desktop_config.json"
    assert place("macos") == mac
    monkeypatch.setenv("XDG_CONFIG_HOME", "/somewhere/else")
    assert place("linux") == "/somewhere/else/Claude/claude_desktop_config.json"
    for ignored in ("", "relative/place", "~/x"):
        monkeypatch.setenv("XDG_CONFIG_HOME", ignored)
        assert place("linux") == linux
    monkeypatch.delenv("XDG_CONFIG_HOME")

    for platform in hostconfig.PLATFORMS:
        places = {
            host: [
                block.where_here
                for block in render(host, client="a", store=PLAIN, platform=platform).blocks
            ]
            for host in LOCAL
        }
        assert places == {
            "claude-desktop": [mac if platform == "macos" else linux],
            "claude-code": [None, ".mcp.json"],
            "chatgpt-desktop": ["~/.codex/config.toml"],
            "codex": [None, "~/.codex/config.toml"],
            "grok-build": ["~/.grok/config.toml", None],
            "openclaw": ["~/.openclaw/openclaw.json"],
            "generic": [None, None],
        }
        # Never the place on Windows, on which the app does not run.
        for found in places.values():
            assert not [text for text in found if text and ("%" in text or "\\" in text)]
        assert render("codex", client="a", store=PLAIN, platform=platform).platform == platform
    # The place of Grok Build's file follows GROK_HOME, as the look at it does.
    monkeypatch.setenv("GROK_HOME", "/somewhere/grok")
    for platform in hostconfig.PLATFORMS:
        grok = render("grok-build", client="a", store=PLAIN, platform=platform).blocks[0]
        assert (grok.where, grok.where_here) == (
            ("~/.grok/config.toml",),
            "/somewhere/grok/config.toml",
        )
    monkeypatch.delenv("GROK_HOME")
    # Without a platform named: the one this runs on.
    here = "macos" if sys.platform == "darwin" else "linux"
    assert hostconfig.platform_name() == here
    assert render("claude-desktop", client="a", store=PLAIN).platform == here
    assert place(here) == render("claude-desktop", client="a", store=PLAIN).blocks[0].where_here
    for unknown in ("windows", "darwin", "Linux", ""):
        with pytest.raises(ValueError, match="platform"):
            render("claude-desktop", client="a", store=PLAIN, platform=unknown)
    assert not home.exists(), "saying where a file lies made something"


def test_the_settings_file_is_fixed_by_the_application_and_the_home(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = "claude_desktop_config.json"
    assert hostconfig.settings_file("claude-desktop", "macos") == (
        home / "Library" / "Application Support" / "Claude" / claude,
        "json",
    )
    assert hostconfig.settings_file("claude-desktop", "linux") == (
        home / ".config" / "Claude" / claude,
        "json",
    )
    for host in ("chatgpt-desktop", "codex"):
        for platform in hostconfig.PLATFORMS:
            assert hostconfig.settings_file(host, platform) == (
                home / ".codex" / "config.toml",
                "toml",
            )
    for platform in hostconfig.PLATFORMS:
        assert hostconfig.settings_file("grok-build", platform) == (
            home / ".grok" / "config.toml",
            "toml",
        )
    # GROK_HOME counts only when it holds an absolute path.
    monkeypatch.setenv("GROK_HOME", str(home / "grok of mine"))
    assert hostconfig.settings_file("grok-build", "linux") == (
        home / "grok of mine" / "config.toml",
        "toml",
    )
    for ignored in ("", "relative/place", "~/x", "."):
        monkeypatch.setenv("GROK_HOME", ignored)
        assert hostconfig.settings_file("grok-build", "linux") == (
            home / ".grok" / "config.toml",
            "toml",
        )
    monkeypatch.delenv("GROK_HOME")
    # CODEX_HOME moves nothing: OpenAI's page does not say that the file moves with it.
    for value in (str(home / "codex of mine"), "", "relative"):
        monkeypatch.setenv("CODEX_HOME", value)
        for host in ("chatgpt-desktop", "codex"):
            assert hostconfig.settings_file(host, "linux") == (
                home / ".codex" / "config.toml",
                "toml",
            )
    monkeypatch.delenv("CODEX_HOME")
    for host in ("claude-code", "openclaw", "generic", *WEB_ONLY, "nothing", "", "../codex"):
        assert hostconfig.settings_file(host, "linux") is None
        assert hostconfig.settings_place(host, "linux") is None
    with pytest.raises(ValueError, match="platform"):
        hostconfig.settings_file("codex", "windows")
    with pytest.raises(ValueError, match="platform"):
        hostconfig.settings_place("grok-build", "windows")
    # A home that cannot be a place gives no file to look at.
    monkeypatch.setenv("HOME", "relative/home")
    for host in ("claude-desktop", "codex", "grok-build"):
        assert hostconfig.settings_file(host, "linux") is None
        assert hostconfig.settings_place(host, "linux") is None
    monkeypatch.setenv("HOME", str(home))

    assert hostconfig.shown_path(home / "a b" / "c.json") == "~/a b/c.json"
    assert hostconfig.shown_path(home / ".codex") == "~/.codex"
    assert hostconfig.shown_path("/somewhere/else/c.json") == "/somewhere/else/c.json"
    assert hostconfig.shown_path(str(home) + "-beside/c.json") == str(home) + "-beside/c.json"
    assert not home.exists()


def test_each_variable_moves_one_file_or_refuses(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The place: the file, its format, the folder it starts from, and the variable that chose."""
    claude = "claude_desktop_config.json"
    hosts = ("claude-desktop", "chatgpt-desktop", "codex", "grok-build")

    def places(platform: str = "linux") -> dict[str, Any]:
        return {host: hostconfig.settings_place(host, platform) for host in hosts}

    plain = {
        "claude-desktop": (home / ".config" / "Claude" / claude, "json", home, None),
        "chatgpt-desktop": (home / ".codex" / "config.toml", "toml", home, None),
        "codex": (home / ".codex" / "config.toml", "toml", home, None),
        "grok-build": (home / ".grok" / "config.toml", "toml", home, None),
    }
    mac = {
        **plain,
        "claude-desktop": (
            home / "Library" / "Application Support" / "Claude" / claude,
            "json",
            home,
            None,
        ),
    }
    assert places() == plain
    assert places("macos") == mac
    for host in hosts:
        for platform in hostconfig.PLATFORMS:
            place = hostconfig.settings_place(host, platform)
            assert place is not None
            assert hostconfig.settings_file(host, platform) == place[:2]
            # The file lies below the folder the place starts from.
            assert place[0].parent.relative_to(place[2]).parts in (
                (".config", "Claude"),
                ("Library", "Application Support", "Claude"),
                (".codex",),
                (".grok",),
            )

    # XDG_CONFIG_HOME moves the file of Claude Desktop, outside macOS, and no other.
    config_home = tmp_path / "config of mine"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    assert places() == {
        **plain,
        "claude-desktop": (
            config_home / "Claude" / claude,
            "json",
            config_home,
            "XDG_CONFIG_HOME",
        ),
    }
    assert places("macos") == mac
    for ignored in ("", "relative/place", "~/x"):
        monkeypatch.setenv("XDG_CONFIG_HOME", ignored)
        assert places() == plain
    monkeypatch.delenv("XDG_CONFIG_HOME")

    # GROK_HOME moves the file of Grok Build, on either system, and no other.
    grok_home = tmp_path / "grok of mine"
    monkeypatch.setenv("GROK_HOME", str(grok_home))
    moved = (grok_home / "config.toml", "toml", grok_home, "GROK_HOME")
    assert places() == {**plain, "grok-build": moved}
    assert places("macos") == {**mac, "grok-build": moved}
    for ignored in ("", "relative/place", "~/x"):
        monkeypatch.setenv("GROK_HOME", ignored)
        assert places() == plain
    monkeypatch.delenv("GROK_HOME")

    # CODEX_HOME moves nothing. (That it refuses a write is the writer's rule.)
    for value in (str(tmp_path / "codex of mine"), "", "relative/place"):
        monkeypatch.setenv("CODEX_HOME", value)
        assert places() == plain
        assert places("macos") == mac
    monkeypatch.delenv("CODEX_HOME")

    # HOME moves all of them.
    other = tmp_path / "another home"
    monkeypatch.setenv("HOME", str(other))
    assert places() == {
        host: (other / place[0].relative_to(home), place[1], other, None)
        for host, place in plain.items()
    }
    # Nothing else of the environment takes part.
    monkeypatch.setenv("HOME", str(home))
    for variable in ("XDG_DATA_HOME", "APPDATA", "CLAUDE_CONFIG_DIR", "GROK_CONFIG", "PWD"):
        monkeypatch.setenv(variable, str(tmp_path / "elsewhere"))
    assert places() == plain
    assert not home.exists(), "saying where a file lies made something"


def test_the_tiles_are_four_and_name_the_programs_that_read_a_file() -> None:
    tiles = [(tile.tile, tile.host, tile.label, tile.readers) for tile in hostconfig.TILES]
    assert tiles == [
        ("claude", "claude-desktop", "Claude Desktop", ("Claude Desktop",)),
        ("chatgpt", "chatgpt-desktop", "ChatGPT", ("ChatGPT", "Codex")),
        ("grok", "grok-build", "Grok Build", ("Grok Build",)),
        ("custom", "generic", "", ()),
    ]
    for tile in hostconfig.TILES:
        entry = known_host(tile.host)
        assert entry.local_program
        # A tile that names a program stands for one with a settings file known here.
        assert bool(tile.label) is (hostconfig.settings_file(tile.host) is not None)
        assert bool(tile.readers) is bool(tile.label)
    # The names whose settings file is the same one.
    assert hostconfig.same_file("chatgpt-desktop") == ("codex",)
    assert hostconfig.same_file("codex") == ("chatgpt-desktop",)
    for host in ("claude-desktop", "grok-build", "claude-code", "generic", "grok-web", "nothing"):
        assert hostconfig.same_file(host) == ()


def test_no_line_for_a_terminal_opens_a_settings_file() -> None:
    # The module once wrote a line for a terminal that made a settings file where none was and
    # opened it in the system's editor. It went with the look that offered it: what such a
    # line does in another program was never tried, and the page now writes the entry itself.
    assert not hasattr(hostconfig, "open_line")
    assert "open_line" not in hostconfig.__all__
    source = Path(hostconfig.__file__).read_text(encoding="utf-8")
    for word in ("open -e", "xdg-open", "pbcopy", "open_line"):
        assert word not in source, word


# -- what must not be in them -----------------------------------------------------


def test_no_secret_appears(monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = {
        "WDVA_PASSPHRASE": "correct-horse-battery-staple-9431",
        "WDVA_KEY": "6b" * 32,
        "WDVA_KEY_FILE": "/home/me/.secret-key-file-7712",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)

    for host in LOCAL + WEB_ONLY:
        config = render(host, client="my-app", store=PLAIN)
        text = render_text(host, client="my-app", store=PLAIN) + json.dumps(config.as_dict())
        for name, value in secrets.items():
            assert value not in text
            assert name not in text
        lowered = text.lower()
        for word in ("passphrase", "password", "token", "api key", "api_key", '"env"', "env ="):
            assert word not in lowered
        # The command names a program, a client and a place. Nothing in it is a credential.
        for found in commands_in(config):
            assert found == expected_command("my-app", PLAIN)


def test_nothing_is_claimed_about_an_application() -> None:
    for host in LOCAL + WEB_ONLY:
        config = render(host, client="my-app", store=PLAIN)
        # The sentences, without the command, whose path is whatever this machine has.
        sentences = [config.label, config.explanation or "", *config.notes]
        sentences += [block.title for block in config.blocks]
        text = " ".join(sentences).lower()
        for claim in (
            "supported",
            "tested",
            "verified",
            "works with",
            "compatible",
            "secure",
            "safe",
            "never leave",
            "private",
        ):
            assert claim not in text, (host, claim)


@pytest.mark.parametrize("host", WEB_ONLY)
def test_web_only_products_get_an_explanation_and_no_configuration(host: str) -> None:
    config = render(host, client="my-app", store=AWKWARD)
    entry = known_host(host)

    assert config.blocks == ()
    assert config.command == ()
    assert config.local_program is False
    explanation = config.explanation
    assert explanation is not None
    assert "\n" not in explanation
    # Grok Bot is no web chat and has a first sentence of its own, pinned in the next test.
    first = (
        "Grok Bot works on a computer in the cloud"
        if host == "grok-bot"
        else f"{entry.label} calls only servers that {entry.destination}'s cloud"
    )
    assert explanation.startswith(first)
    assert "on this computer instead" in explanation
    # "Cannot be connected", never "cannot reach": by xAI's own page a Bot can be allowed to
    # run commands on the owner's computer, and such a Bot reaches what the account reaches.
    assert "cannot be connected to this vault and there is nothing to configure. " in explanation
    assert "cannot reach" not in explanation
    another_way = (
        "By the same documentation a Bot can be allowed to run commands on this computer; "
        "such a Bot is a program running as you and needs no entry. "
    )
    assert (another_way in explanation) is (host == "grok-bot")
    assert "  " not in explanation
    receiver = "the service" if host == "grok-bot" else entry.destination
    assert f"Text you paste goes to {receiver} like any other message; " in explanation
    assert "neither limits nor records" in explanation

    text = render_text(host, client="my-app", store=AWKWARD)
    for absent in ("mcpServers", "mcp_servers", sys.executable, AWKWARD, "my-app", "--client"):
        assert absent not in text
    # No command is offered that does not exist.
    assert "wdva gate" not in text
    assert entry.source in text
    assert f"read on {READ[host]}." in text.replace("\n", " ")


def test_what_is_said_of_grok_bot_names_no_company_and_no_cloud_of_one() -> None:
    # Its maker's pages, as read on 2026-11-15: a Bot works on a computer in the cloud, which
    # they place in another company's cloud than the one this project names for Grok; requests
    # go to that company's servers and prompts to model providers; and a Bot adds a server by
    # URL or by a command that runs on its own computer. So the paragraph does not say whose
    # cloud it is, not that a Bot calls only servers some cloud can reach, and not who gets
    # what is pasted.
    config = render("grok-bot", client="my-app", store=PLAIN)
    assert config.explanation == (
        "Grok Bot works on a computer in the cloud and starts its tools there, according to "
        "its maker's documentation. That computer is not this one, so it cannot be connected "
        "to this vault and there is nothing to configure. By the same documentation a Bot can "
        "be allowed to run commands on this computer; such a Bot is a program running as you "
        "and needs no entry. Use Grok Build on this computer instead: the tile "
        '"Grok" on Home connects it, or copy the text you want it to see into the '
        "conversation yourself. Text you paste goes to the service like any other message; "
        f"{PRODUCT} neither limits nor records it."
    )
    assert config.notes == (
        "Source: https://docs.x.ai/grok-bot/computer-and-apps, read on 2026-11-15.",
    )
    printed = " ".join(render_text("grok-bot", client="my-app", store=PLAIN).split())
    for untrue in ("xAI", "'s cloud", "calls only servers", "can reach over the internet"):
        assert untrue not in printed, untrue
    # The three web chats keep their sentence, each with its own provider.
    for host in ("chatgpt-web", "claude-web", "grok-web"):
        other = render(host, client="my-app", store=PLAIN).explanation
        assert other is not None
        assert f"{known_host(host).destination}'s cloud can reach over the internet" in other
        assert "works on a computer in the cloud" not in other
        assert "the service" not in other
    # The documents: no sentence that names Grok Bot says whose cloud it works in, unless it
    # says so of the company its maker's pages name, and none says that what it gets goes to
    # the maker.
    root = Path(__file__).resolve().parent.parent
    pages = ("README.md", "CHANGELOG.md", "docs/GATE.md", "docs/THREAT_MODEL.md")
    said = 0
    for page in pages:
        whole = " ".join((root / page).read_text(encoding="utf-8").split())
        for sentence in re.split(r"(?<=[.?]) ", whole):
            if "Grok Bot" not in sentence:
                continue
            said += 1
            for untrue in ("xAI's cloud", "makers' cloud", "maker's cloud", "to xAI"):
                assert untrue not in sentence, f"{page}: {sentence}"
    assert said >= 12
    guide = " ".join((root / "docs" / "GATE.md").read_text(encoding="utf-8").split())
    assert (
        "and Grok Bot works on a computer in the cloud (by its maker's pages, in Cursor's cloud)."
        in guide
    )


# -- names -----------------------------------------------------------------------


@pytest.mark.parametrize("name", GOOD_NAMES)
def test_good_names_are_accepted(name: str) -> None:
    assert check_client_name(name) == name
    assert host_command(name, PLAIN)[9] == name
    for host in LOCAL:
        for found in commands_in(render(host, client=name, store=PLAIN)):
            assert found == expected_command(name, PLAIN)


@pytest.mark.parametrize("name", [*BAD_NAMES, None, 5, ["a"], b"abc"])
def test_bad_names_are_refused(name: Any) -> None:
    with pytest.raises(ValueError, match="cannot be used as a name") as raised:
        check_client_name(name)
    assert len(str(raised.value)) < 200
    assert "\n" not in str(raised.value)
    with pytest.raises(ValueError, match="cannot be used as a name"):
        host_command(name, PLAIN)
    for host in LOCAL + WEB_ONLY:
        with pytest.raises(ValueError, match="cannot be used as a name"):
            render(host, client=name, store=PLAIN)
        with pytest.raises(ValueError, match="cannot be used as a name"):
            render_text(host, client=name, store=PLAIN)


# -- the SDK ---------------------------------------------------------------------


def test_the_missing_sdk_error_carries_the_one_install_line() -> None:
    assert INSTALL_LINE == (
        'pip install "wdva[gate] @ git+https://github.com/zd87pl/private-ai-adapters"'
    )
    error = missing_sdk_error()
    assert isinstance(error, MissingDependencyError)
    assert isinstance(error, ImportError)
    assert str(error) == (
        "the MCP server needs the MCP SDK. Install it into the same environment with:  "
        + INSTALL_LINE
    )
    assert shlex.split(INSTALL_LINE)[:2] == ["pip", "install"]


def test_every_install_line_names_the_repository_which_is_written_in_one_place() -> None:
    # The package is not on PyPI: `pip install "wdva[pdf]"` would find nothing.
    assert REPOSITORY == "git+https://github.com/zd87pl/private-ai-adapters"
    assert install_line("gate") == INSTALL_LINE
    assert install_line("pdf") == f'pip install "wdva[pdf] @ {REPOSITORY}"'
    assert shlex.split(install_line("pdf")) == ["pip", "install", f"wdva[pdf] @ {REPOSITORY}"]
    # The extras the lines name are extras the package has.
    project = Path(__file__).resolve().parent.parent / "pyproject.toml"
    extras = project.read_text(encoding="utf-8").split("[project.optional-dependencies]")[1]
    for extra in ("gate", "pdf"):
        assert re.search(rf"^{extra} = \[", extras.split("[project.scripts]")[0], re.M), extra
    # One place: no other module of the gate spells the address out.
    package = Path(hostconfig.__file__).resolve().parent
    address = REPOSITORY.split("://", 1)[1]
    holders = [
        path.relative_to(package).as_posix()
        for path in sorted(package.rglob("*.py"))
        if address in path.read_text(encoding="utf-8")
    ]
    assert holders == ["hostconfig.py"]
    assert Path(hostconfig.__file__).read_text(encoding="utf-8").count(address) == 1


# -- the engine that writes answers -------------------------------------------------------------


def test_the_answers_install_line_is_the_command_the_setup_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wdva.gate import enginesetup

    wanted = enginesetup.package()
    if wanted is None:
        pytest.skip("answers are not offered on this platform")
    requirement = f"llama-cpp-python @ {wanted.url}#sha256={wanted.sha256}"
    assert requirement.startswith("llama-cpp-python @ https://github.com/")
    programs = tmp_path / "programs"
    programs.mkdir()
    uv = programs / "uv"
    uv.write_text("#!/bin/sh\nexit 0\n")
    uv.chmod(0o755)
    monkeypatch.setenv("PATH", str(programs))
    # A pasted line must not install into another Python: this one is named by its full path.
    python = tmp_path / "an environment" / "bin" / "python"
    monkeypatch.setattr(sys, "executable", str(python))
    start = [str(uv), "pip", "install", "--no-config", "--python", str(python), "--no-deps"]

    line = hostconfig.answers_install_line()

    assert shlex.split(line) == [*start, requirement]
    assert "\n" not in line
    assert line == enginesetup.install_command().line
    again = ["--reinstall-package", "llama-cpp-python", "--no-cache"]
    assert shlex.split(hostconfig.answers_install_line(replace=True)) == [
        *start,
        *again,
        requirement,
    ]

    # Without uv: this Python's own pip, where it has one. With neither: the line for uv.
    uv.unlink()
    if importlib.util.find_spec("pip") is not None:
        expected = [str(python), "-m", "pip", "install", "--isolated"]
        expected += ["--disable-pip-version-check", "--no-input", "--no-deps", requirement]
    else:
        expected = ["uv", *start[1:], requirement]
    assert shlex.split(hostconfig.answers_install_line()) == expected
    assert "answers_install_line" in hostconfig.__all__


def test_the_answers_install_line_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from wdva.gate import enginesetup

    if enginesetup.package() is None:
        pytest.skip("answers are not offered on this platform")

    def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a program was started")

    monkeypatch.setattr(subprocess, "Popen", never)
    monkeypatch.setattr(subprocess, "run", never)
    assert hostconfig.answers_install_line()


def test_there_is_no_answers_install_line_where_answers_are_not_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wdva.gate import enginesetup

    # A Mac with an Intel processor, for which the list of measured models has no ready file.
    monkeypatch.setattr(enginesetup, "platform_key", lambda: None)
    with pytest.raises(WDVAError, match="answers are not offered on this computer"):
        hostconfig.answers_install_line()


def test_the_package_itself_names_no_engine() -> None:
    # `wdva gate setup` installs the engine, by the address and hash of the list of measured
    # models. A package whose own requirements named a file by its address could not go to
    # the public index, and the installer the guide recommends would not compare the hash.
    project = Path(__file__).resolve().parent.parent / "pyproject.toml"
    text = project.read_text(encoding="utf-8")
    assert "llama-cpp-python" not in text
    assert "allow-direct-references" not in text
    extras = text.split("[project.optional-dependencies]")[1].split("[project.scripts]")[0]
    assert not re.search(r"^answers = \[", extras, re.M)
    assert " @ " not in extras
    # The type checker answers the same whether or not the engine is installed.
    assert '"llama_cpp", "llama_cpp.*"' in text.split("[[tool.mypy.overrides]]")[1]


def test_sdk_status_matches_this_environment() -> None:
    status = sdk_status()
    assert list(status) == ["sdk", "version", "python", "message"]
    assert status["python"] is (sys.version_info >= (3, 11))
    installed = all(
        importlib.util.find_spec(name) is not None for name in ("mcp", "pydantic", "anyio")
    )
    if installed:
        assert status["version"] == importlib.metadata.version("mcp")
    else:
        assert (status["sdk"], status["version"]) == (False, None)
    assert (status["message"] is None) is (status["sdk"] and status["python"])


def fake_environment(
    monkeypatch: pytest.MonkeyPatch,
    *,
    python: tuple[int, int],
    modules: tuple[str, ...],
    version: str | None,
) -> None:
    def find_spec(name: str, package: str | None = None) -> object | None:
        return object() if name in modules else None

    def installed_version(name: str) -> str:
        if name != "mcp" or version is None:
            raise importlib.metadata.PackageNotFoundError(name)
        return version

    monkeypatch.setattr(sys, "version_info", (*python, 0, "final", 0))
    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    monkeypatch.setattr(importlib.metadata, "version", installed_version)


SDK = ("mcp", "pydantic", "anyio")
INSTALL_MESSAGE = (
    "the MCP server needs the MCP SDK. Install it into the same environment with:  " + INSTALL_LINE
)


@pytest.mark.parametrize(
    ("python", "modules", "version", "expected"),
    [
        ((3, 11), SDK, "2.3.0", {"sdk": True, "python": True, "message": None}),
        ((3, 13), SDK, "2.10.1", {"sdk": True, "python": True, "message": None}),
        ((3, 12), SDK, None, {"sdk": True, "python": True, "message": None}),
        ((3, 11), (), None, {"sdk": False, "python": True, "message": INSTALL_MESSAGE}),
        (
            (3, 11),
            ("pydantic", "anyio"),
            None,
            {"sdk": False, "python": True, "message": INSTALL_MESSAGE},
        ),
        (
            (3, 11),
            ("mcp", "anyio"),
            "2.3.0",
            {"sdk": False, "python": True, "message": INSTALL_MESSAGE},
        ),
        ((3, 11), SDK, "1.26.0", {"sdk": False, "python": True, "message": INSTALL_MESSAGE}),
        ((3, 11), SDK, "2.2.9", {"sdk": False, "python": True, "message": INSTALL_MESSAGE}),
        ((3, 11), SDK, "3.0.0", {"sdk": False, "python": True, "message": INSTALL_MESSAGE}),
        ((3, 11), SDK, "unknown", {"sdk": False, "python": True, "message": INSTALL_MESSAGE}),
        (
            (3, 10),
            SDK,
            "2.3.0",
            {"sdk": True, "python": False, "message": "the MCP server needs Python 3.11 or newer"},
        ),
        (
            (3, 10),
            (),
            None,
            {"sdk": False, "python": False, "message": "the MCP server needs Python 3.11 or newer"},
        ),
    ],
)
def test_sdk_status_says_what_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    python: tuple[int, int],
    modules: tuple[str, ...],
    version: str | None,
    expected: dict[str, Any],
) -> None:
    fake_environment(monkeypatch, python=python, modules=modules, version=version)
    status = sdk_status()
    reported = version if set(SDK) <= set(modules) else None
    assert status == {**expected, "version": reported}


def test_nothing_here_loads_the_sdk_or_opens_a_socket() -> None:
    program = (
        "import sys\n"
        "from wdva.gate import hostconfig\n"
        "hostconfig.sdk_status()\n"
        "for entry in hostconfig.KNOWN_HOSTS:\n"
        "    hostconfig.render_text(entry.id, client='my-app', store='/srv/vault')\n"
        "loaded = sorted(name for name in ('mcp', 'mcp_types', 'pydantic', 'anyio') "
        "if name in sys.modules)\n"
        "print(loaded)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, check=True, timeout=120
    )
    assert done.stdout.strip() == "[]"

    source = Path(hostconfig.__file__).read_text(encoding="utf-8")
    for line in source.splitlines():
        assert not re.match(
            r"\s*(import|from)\s+(socket|http|mcp|pydantic|anyio|subprocess)\b", line
        )
    for word in ("open(", "write_text", "write_bytes", "os.replace", "subprocess"):
        assert word not in source


# -- can the command of a configuration start at all? ----------------------------------------


def run_config(*arguments: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """``wdva gate config`` as a child process, away from the source tree."""
    done = subprocess.run(
        [sys.executable, "-m", "wdva", "gate", "config", *arguments],
        capture_output=True,
        text=True,
        timeout=120,
        cwd="/",
        env=env,
        check=False,
    )
    return done.returncode, done.stdout, done.stderr


def test_the_start_check_tries_this_python_the_way_the_command_runs_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wdva.gate.app import startcheck

    argv = startcheck._child_argv()
    command = host_command("my-app", "/srv/vault")
    # The same interpreter, in the same isolated mode, as the command of a configuration.
    assert argv[:4] == command[:4] == [sys.executable, "-I", "-X", "utf8"]
    assert argv[4] == "-c"
    assert "import wdva.gate" in argv[5]

    # Here the package is installed where an isolated Python finds it.
    problem = startcheck.start_problem()
    if all(importlib.util.find_spec(name) for name in ("mcp", "pydantic", "anyio")):
        assert problem is None
    else:
        assert problem == str(missing_sdk_error())

    # A Python that does not find the package: the sentence about virtual environments.
    monkeypatch.setattr(
        startcheck, "_child_argv", lambda: [sys.executable, "-I", "-c", "import no_such_wdva"]
    )
    assert startcheck.start_problem() == startcheck.NOT_FOUND_MESSAGE
    assert "virtual environment" in startcheck.NOT_FOUND_MESSAGE
    # One that finds the package and not the SDK: what to install.
    monkeypatch.setattr(
        startcheck, "_child_argv", lambda: [sys.executable, "-c", "raise SystemExit(3)"]
    )
    assert startcheck.start_problem() == str(missing_sdk_error())
    # One that cannot be started, and one that hangs: a sentence, never an exception.
    monkeypatch.setattr(startcheck, "_child_argv", lambda: ["/nonexistent/python", "-c", "0"])
    assert "could not be started" in (startcheck.start_problem() or "")
    monkeypatch.setattr(
        startcheck,
        "_child_argv",
        lambda: [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    assert "TimeoutExpired" in (startcheck.start_problem(timeout=0.2) or "")


@pytest.mark.skipif(sys.version_info < (3, 11), reason="the MCP server needs Python 3.11")
def test_the_config_command_tries_the_command_before_it_prints_it() -> None:
    if sdk_status()["message"] is not None:
        pytest.skip("this environment has no MCP SDK, which the text itself says")
    code, out, err = run_config("claude-desktop", "--client", "claude-desktop", "--store", "/srv/v")
    assert (code, err) == (0, "")
    printed = json.loads(out.split("\n\n")[2])
    assert printed["mcpServers"][SLUG]["args"][-2:] == ["--store", "/srv/v"]


def test_the_config_command_exits_1_with_the_reason_when_the_start_check_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from wdva import cli
    from wdva.gate.app import startcheck

    if sdk_status()["message"] is not None:
        pytest.skip("without the SDK or on an old Python the text says so and nothing is tried")
    tried: list[int] = []

    def fails() -> str:
        tried.append(1)
        return startcheck.NOT_FOUND_MESSAGE

    monkeypatch.setattr(startcheck, "start_problem", fails)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["gate", "config", "claude-code", "--client", "claude-code", "--store", "/v"])
    shown = capsys.readouterr()
    assert stopped.value.code == 1
    assert shown.out == "", "a configuration that cannot work was printed"
    assert startcheck.NOT_FOUND_MESSAGE in shown.err
    assert tried == [1]
    # A product that starts no program has nothing to try, and gets its explanation.
    code = cli.main(["gate", "config", "chatgpt-web", "--client", "my-app", "--store", "/v"])
    shown = capsys.readouterr()
    assert code == 0
    assert "cannot be connected to this vault" in shown.out.replace("\n", " ")
    assert tried == [1]
