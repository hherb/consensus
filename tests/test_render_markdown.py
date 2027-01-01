"""The transcript's Markdown renderer, run for real in Node (skipped without)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

UTILS = Path(__file__).parent.parent / "consensus" / "static" / "utils.js"
NODE = shutil.which("node")
NODE_TIMEOUT = 30  # seconds

#: ``escHtml`` needs a DOM element; this stands in for the browser's.
SCRIPT = """
globalThis.document = { createElement: () => ({
    set textContent(s) { this.innerHTML = String(s).replace(/&/g, '&amp;')
        .replace(/</g, '&lt;').replace(/>/g, '&gt;'); } }) };
// A data: URL is an ES module in every Node, a bare .js file only in new ones.
const { readFileSync } = await import('node:fs');
const { renderMarkdown } = await import('data:text/javascript,'
    + encodeURIComponent(readFileSync(process.argv[1], 'utf8')));
process.stdout.write(JSON.stringify(renderMarkdown(process.argv[2])));
"""

pytestmark = pytest.mark.skipif(NODE is None, reason="needs Node")


def render(text: str) -> str:
    """Return the HTML ``renderMarkdown`` produces, without newlines."""
    done = subprocess.run(
        [NODE, "--input-type=module", "-e", SCRIPT, str(UTILS), text],
        capture_output=True, text=True, check=True, timeout=NODE_TIMEOUT)
    return json.loads(done.stdout).replace("\n", "")


def test_indented_items_nest():
    assert render("- a\n    - b\n        - c\n- d") == (
        "<ul><li>a<ul><li>b<ul><li>c</li></ul></li></ul></li>"
        "<li>d</li></ul>")


def test_uneven_indents_stay_well_formed():
    assert render("  - a\n      - b\n    - c\n- d") == (
        "<ul><li>a<ul><li>b</li></ul><ul><li>c</li></ul></li></ul>"
        "<ul><li>d</li></ul>")


def test_text_around_a_list_stays_outside_it():
    assert render("before\n- **a**\nafter") == (
        "<p>before</p><ul><li><strong>a</strong></li></ul><p>after</p>")


def test_code_block_is_left_alone():
    html = render("x\n```yaml\n- a: *b*\n  - <c>\n```\ny")
    assert html == ("<p>x</p><pre><code>- a: *b*  - &lt;c&gt;</code></pre>"
                    "<p>y</p>")


def test_html_is_escaped():
    assert "<img" not in render("- <img src=x>\n    - <img src=y>")


def test_blank_item_does_not_break_the_list():
    assert render("- a\n-  ") == "<ul><li>a</li><li> </li></ul>"


def test_each_code_block_keeps_its_own_text():
    assert render("```\na\n```\n```\nb\n```") == (
        "<pre><code>a</code></pre><pre><code>b</code></pre>")


def test_star_bullets_and_numbered_lists():
    assert render("* a\n* b") == "<ul><li>a</li><li>b</li></ul>"
    assert render("1. a\n2. b") == "<ol><li>a</li><li>b</li></ol>"
