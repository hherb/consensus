"""The human input form, run for real in Node on a small stand-in DOM."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from consensus.methods import get_method
from consensus.methods.phases._argument_helpers import record_moves
from consensus.structured_input import build_input_spec
from tests.test_argument_mapping import ANA, BEN, _move, _with_claims

STATIC = Path(__file__).parent.parent / "consensus" / "static"
NODE = shutil.which("node")
NODE_TIMEOUT = 30  # seconds

#: Builds the form from a spec, fills in only ``reasoning`` and submits.
#: As in a browser, a ``<select>`` starts on its first option.
SCRIPT = r"""
const makeElement = (tag) => ({
    dataset: {}, children: [], on: {}, value: '', innerHTML: '',
    setAttribute() {},
    addEventListener(name, handler) { this.on[name] = handler; },
    appendChild(child) {
        this.children.push(child);
        if (tag === 'select' && this.children.length === 1)
            this.value = child.value;
        return child;
    },
    insertBefore(child) { this.children.push(child); },
    set textContent(s) { this.innerHTML = String(s).replace(/&/g, '&amp;')
        .replace(/</g, '&lt;').replace(/>/g, '&gt;'); },
    get textContent() { return this.innerHTML; } });
globalThis.document = { createElement: makeElement };
const { readFileSync } = await import('node:fs');
const [dir, spec] = process.argv.slice(1);
const moduleUrl = (source) => 'data:text/javascript,'
    + encodeURIComponent(source).replace(/'/g, '%27');
const utils = moduleUrl(readFileSync(dir + '/utils.js', 'utf8'));
const { renderStructuredForm } = await import(moduleUrl(
    readFileSync(dir + '/structured-form.js', 'utf8')
        .replace('./utils.js', utils)));
let sent = null;
const form = renderStructuredForm(JSON.parse(spec), {
    onSubmit: (payload) => { sent = payload; }, onSkip() {} });
const flatten = (e) => [e, ...e.children.flatMap(flatten)];
const elements = flatten(form);
const byClass = (name) =>
    elements.find(e => (e.className || '').split(' ').includes(name));
elements.find(e => e.dataset.key === 'reasoning').value = 'nothing new';
byClass('sf-submit').on.click();
process.stdout.write(JSON.stringify({ sent,
    title: byClass('sf-title').innerHTML,
    error: byClass('sf-error').textContent }));
"""


@pytest.mark.skipif(NODE is None, reason="needs Node")
def test_heading_is_safe_markdown_and_an_untouched_row_is_left_out():
    disc = _with_claims()
    record_moves(disc.method_state, BEN, [
        _move("C1", "opposes", "<img src=x onerror=alert(1)> is a point")])
    spec = build_input_spec(get_method("argument_mapping"), ANA, disc)
    done = subprocess.run(
        [NODE, "--input-type=module", "-e", SCRIPT, str(STATIC),
         json.dumps(spec)],
        capture_output=True, text=True, check=True, timeout=NODE_TIMEOUT)
    shown = json.loads(done.stdout)
    assert "<img" not in shown["title"] and "&lt;img" in shown["title"]
    assert "<ul><li><strong>C1</strong>" in shown["title"]
    assert shown["error"] == ""
    assert shown["sent"] == {"reasoning": "nothing new"}
