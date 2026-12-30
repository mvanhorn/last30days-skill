"""Extras-host box-chrome X login helper (skills/.../scripts/box_chrome_login.py).

Locks: a MacBook never gets a launch command and never spawns box-chrome (even
with --exec); an extras host with box-chrome on PATH documents the last30days
extras port 18800; and the SKILL.md recipe is present in the Auto flow and the
repair section with the MacBook-skip and no-.env-cookie rules. No cookie values
are ever produced (the helper reads none).
"""

from pathlib import Path
from unittest import mock

import pytest

import box_chrome_login as bcl
from lib import chrome_cdp

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "last30days" / "SKILL.md"


def test_extras_port_is_18800_and_matches_chrome_cdp():
    assert bcl.EXTRAS_CDP_PORT == 18800
    assert bcl.EXTRAS_CDP_PORT == chrome_cdp._BOX_CHROME_PORT


def test_macbook_gets_no_launch_command():
    with mock.patch("lib.env.x_extras_enabled", return_value=False):
        recipe = bcl.build_recipe({})
    assert recipe["applies"] is False
    assert recipe["command"] is None
    assert recipe["env"] is None
    rendered = bcl.render_recipe(recipe).lower()
    assert "not an extras host" in rendered or "no box-chrome login" in rendered.replace("-", "")


def test_extras_with_box_chrome_documents_18800():
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value="/usr/local/bin/box-chrome"),
    ):
        recipe = bcl.build_recipe({})
    assert recipe["applies"] is True
    assert recipe["command"] == ["/usr/local/bin/box-chrome", "--new-window", "https://x.com/login"]
    assert recipe["env"]["SAND_CHROME_REMOTE_DEBUG_PORT"] == "18800"
    assert recipe["env"]["CHROME_USER_DATA_DIR"]
    rendered = bcl.render_recipe(recipe)
    assert "SAND_CHROME_REMOTE_DEBUG_PORT=18800" in rendered
    assert "box-chrome" in rendered
    # The pin guidance names the endpoint but never a cookie value.
    assert "BROWSER_CDP_URL=http://127.0.0.1:18800" in rendered


def test_helper_launches_via_box_chrome_without_custom_class():
    """Launch through the box-chrome wrapper (it sets --class=box-chrome); never
    a raw chrome with a custom --class, which is what failed live."""
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value="/usr/local/bin/box-chrome"),
    ):
        recipe = bcl.build_recipe({})
    assert recipe["command"][0].endswith("box-chrome")
    assert not any(arg.startswith("--class") for arg in recipe["command"])
    assert "google-chrome" not in " ".join(recipe["command"])


def test_extras_without_box_chrome_guides_pin():
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value=None),
    ):
        recipe = bcl.build_recipe({})
    assert recipe["applies"] is True
    assert recipe["command"] is None
    assert "BROWSER_CDP_URL" in recipe["note"]


def test_main_exec_keeps_explicit_native_selection():
    for selection in ("egolite", "egolite,firefox", "zen", "zen,firefox", "zen,egolite"):
        config = {"FROM_BROWSER": selection, "BROWSER_CONSENT": "true"}
        with (
            mock.patch("lib.env.x_extras_enabled", return_value=True),
            mock.patch.object(bcl.env, "get_config", return_value=config),
            mock.patch.object(bcl, "_ensure_private_profile_dir") as profile_dir,
            mock.patch("shutil.which", side_effect=AssertionError("native selection must skip helper lookup")) as which,
            mock.patch("subprocess.Popen") as popen,
        ):
            assert bcl.main(["--exec", "--json"]) == 0
        which.assert_not_called()
        profile_dir.assert_not_called()
        popen.assert_not_called()


@pytest.mark.parametrize("selection", ["egolite,chrome", "zen,chrome", "zen,egolite,chromium"])
def test_native_and_explicit_chrome_allow_the_extras_recipe(selection):
    config = {"FROM_BROWSER": selection, "BROWSER_CONSENT": "true"}
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value="/usr/local/bin/box-chrome"),
    ):
        recipe = bcl.build_recipe(config)
    assert recipe["applies"]
    assert recipe["command"] == ["/usr/local/bin/box-chrome", "--new-window", "https://x.com/login"]


def test_main_exec_never_spawns_on_macbook():
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=False),
        mock.patch.object(bcl.env, "get_config", return_value={}),
        mock.patch("subprocess.Popen", side_effect=AssertionError("no spawn on MacBook")),
    ):
        assert bcl.main(["--exec"]) == 0


def test_main_exec_missing_box_chrome_does_not_spawn():
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value=None),
        mock.patch.object(bcl.env, "get_config", return_value={}),
        mock.patch("subprocess.Popen", side_effect=AssertionError("no spawn without box-chrome")),
    ):
        assert bcl.main(["--exec"]) == 0


def test_main_exec_spawns_box_chrome_on_extras_with_18800(tmp_path):
    popen = mock.MagicMock()
    profile = tmp_path / "x-chrome"
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value="/usr/local/bin/box-chrome"),
        mock.patch.object(bcl.env, "get_config", return_value={}),
        mock.patch.object(bcl, "_default_profile_dir", return_value=str(profile)),
        mock.patch("subprocess.Popen", popen),
    ):
        rc = bcl.main(["--exec"])
    assert rc == 0
    assert profile.is_dir()
    popen.assert_called_once()
    args, kwargs = popen.call_args
    assert args[0] == ["/usr/local/bin/box-chrome", "--new-window", "https://x.com/login"]
    assert kwargs["env"]["SAND_CHROME_REMOTE_DEBUG_PORT"] == "18800"
    assert kwargs["env"]["CHROME_USER_DATA_DIR"] == str(profile)


def test_default_run_prints_but_does_not_spawn():
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value="/usr/local/bin/box-chrome"),
        mock.patch.object(bcl.env, "get_config", return_value={}),
        mock.patch("subprocess.Popen", side_effect=AssertionError("no --exec = no spawn")),
    ):
        assert bcl.main([]) == 0


# --- Official-only host (LAST30DAYS_HOST=grok-bot) --------------------------

GROK_BOT_CONFIG = {"LAST30DAYS_HOST": "grok-bot"}


def test_grok_bot_host_gets_no_launch_command_even_when_extras_apply():
    """U6: an official-only host gets the same no-launch recipe as a MacBook
    even when the extras signals (Linux / box-chrome on PATH) are present."""
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True) as extras_enabled,
        mock.patch("shutil.which", return_value="/usr/local/bin/box-chrome"),
    ):
        recipe = bcl.build_recipe(dict(GROK_BOT_CONFIG))
    extras_enabled.assert_not_called()
    assert recipe["applies"] is False
    assert recipe["command"] is None
    assert recipe["env"] is None
    note = recipe["note"].lower()
    rendered = bcl.render_recipe(recipe).lower()
    assert "no launch needed" in rendered
    # R4: nothing in the Grok Bot output names the cookie machinery.
    for banned in ("cookie", "cdp", "bird", "auth_token", "ct0", "keychain"):
        assert banned not in note, f"{banned!r} leaked into Grok Bot note"
        assert banned not in rendered, f"{banned!r} leaked into Grok Bot output"


def test_grok_bot_bird_pin_reenables_box_chrome_recipe():
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value="/usr/local/bin/box-chrome"),
    ):
        recipe = bcl.build_recipe({**GROK_BOT_CONFIG, "LAST30DAYS_X_BACKEND": "bird"})
    assert recipe["applies"] is True
    assert recipe["command"] == ["/usr/local/bin/box-chrome", "--new-window", "https://x.com/login"]


def test_main_exec_never_spawns_on_grok_bot_host():
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value="/usr/local/bin/box-chrome"),
        mock.patch.object(bcl.env, "get_config", return_value=dict(GROK_BOT_CONFIG)),
        mock.patch("os.makedirs", side_effect=AssertionError("no profile dir on Grok Bot")),
        mock.patch("subprocess.Popen", side_effect=AssertionError("no spawn on Grok Bot")),
    ):
        assert bcl.main(["--exec"]) == 0


def test_linux_and_mac_mini_recipe_unchanged_without_host_signal():
    """R14/R15: without LAST30DAYS_HOST the extras recipe is what it was."""
    with (
        mock.patch("lib.env.x_extras_enabled", return_value=True),
        mock.patch("shutil.which", return_value="/usr/local/bin/box-chrome"),
    ):
        recipe = bcl.build_recipe({})
    assert recipe["applies"] is True
    assert recipe["command"] == ["/usr/local/bin/box-chrome", "--new-window", "https://x.com/login"]


# --- SKILL.md recipe contract ---------------------------------------------


def _skill():
    from tests.skill_contract import reference_text

    return reference_text("setup-wizard")


def test_skill_md_references_helper_in_flows_and_repair():
    text = _skill()
    # Auto Modal flow, Non-Modal Prose flow, and the repair section each point
    # at the helper.
    assert text.count("box_chrome_login.py") >= 3


def test_skill_md_keeps_zen_and_egolite_native_in_onboarding_and_repair():
    route = "`FROM_BROWSER` selects `zen` or `egolite` without `chrome` or `chromium`"
    lines = _skill().splitlines()
    paths = [line for line in lines if line.startswith((
        "**Extras-host X login", "     - **Extras hosts", "- **Live Chrome login over CDP",
    ))]
    assert len(paths) == 3
    assert all(route in line for line in paths)


def test_skill_md_documents_18800_launch_and_macbook_skip():
    text = _skill()
    assert "SAND_CHROME_REMOTE_DEBUG_PORT=18800" in text
    assert "X on Linux / Mac mini (repair)" in text
    # The repair recipe is rescoped off Grok Bot (R15): that host has its own
    # official-only flow and never launches box-chrome.
    assert "X on Linux / Grok Bot / Mac mini" not in text
    # MacBook must be told to skip the box-chrome path.
    assert "MacBook SKIPS" in text or "MacBook does NOT" in text


def test_skill_md_pins_browser_cdp_url_not_raw_cookies():
    text = _skill()
    assert "BROWSER_CDP_URL=http://127.0.0.1:18800" in text
    # The recipe must forbid writing the raw cookie pair to .env.
    assert "never `AUTH_TOKEN`/`CT0`" in text or "Do NOT write `AUTH_TOKEN`" in text
