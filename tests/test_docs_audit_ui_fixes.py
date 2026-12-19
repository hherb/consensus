"""Fixes for bugs the 2026-12-18 docs audit found in the setup UI.

There is no JS test harness, so the frontend halves are pinned by reading
the static files: an id the JS looks up must exist in ``index.html``, and
the Prompts dialog must offer every task the moderator looks up.
"""

import re
from pathlib import Path

import pytest

from consensus.app_api.catalog import PromptTaskError
from consensus.db.prompts import PROMPT_TASKS

STATIC = Path(__file__).resolve().parents[1] / "consensus" / "static"


def _provider(app, name):
    return next(p for p in app.db.get_providers() if p["name"] == name)


# --- Editing a provider kept wiping its key variable ------------------------

def test_editing_a_provider_keeps_its_key_variable(app):
    """The dialog never sees ``api_key_env`` (it is redacted), so it sends
    it back empty; that must not clear the stored name."""
    before = _provider(app, "Anthropic")
    assert "api_key_env" not in app.get_providers()[0]  # still redacted
    app.update_provider(before["id"], name="Anthropic (work)", api_key_env="")
    after = _provider(app, "Anthropic (work)")
    assert after["api_key_env"] == before["api_key_env"] == "ANTHROPIC_API_KEY"


def test_a_new_key_variable_is_still_saved(app):
    pid = _provider(app, "Anthropic")["id"]
    app.update_provider(pid, api_key_env="WORK_ANTHROPIC_KEY")
    assert _provider(app, "Anthropic")["api_key_env"] == "WORK_ANTHROPIC_KEY"


def test_provider_dialog_leaves_an_empty_variable_out_of_the_update():
    js = (STATIC / "providers.js").read_text()
    assert "keyEnv || undefined" in js


# --- Devil's Advocate prompts were saved with an empty task -----------------

def test_prompt_dialog_offers_every_task_the_moderator_uses():
    html = (STATIC / "index.html").read_text()
    select = re.search(r'<select id="prompt-task">(.*?)</select>', html, re.S)
    offered = set(re.findall(r'<option value="([^"]+)"', select.group(1)))
    assert offered == PROMPT_TASKS


@pytest.mark.parametrize("task", ["", "custom", "turn_devil"])
def test_saving_a_prompt_under_an_unused_task_is_refused(app, task):
    with pytest.raises(PromptTaskError, match="Unknown prompt task"):
        app.save_prompt(0, "P", "participant", "ai", task, "content")


def test_devils_advocate_prompt_edits_keep_their_task(app):
    da = next(p for p in app.get_prompts()
              if p["task"] == "system_devils_advocate")
    app.save_prompt(da["id"], da["name"], da["role"], da["target"],
                    "system_devils_advocate", "Argue the other side.")
    row = app.db.get_prompt_by_task("participant", "ai", "system_devils_advocate")
    assert row["content"] == "Argue the other side."


# --- Suggest Method looked up a textarea id that does not exist ---------------

def test_suggest_method_reads_the_real_topic_textarea():
    js = (STATIC / "setup.js").read_text()
    html = (STATIC / "index.html").read_text()
    body = js[js.index("export function initMethodRecommendation"):
              js.index("function renderRecommendations")]
    ids = set(re.findall(r"\$\('#([\w-]+)'\)", body))
    assert "topic" not in ids
    assert "topic-input" in ids
    for element_id in ids:
        assert f'id="{element_id}"' in html, element_id
