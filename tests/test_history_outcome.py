"""The History tab's outcome control, run for real in Node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

HISTORY = (Path(__file__).parent.parent / "consensus" / "static"
           / "history.js")
NODE = shutil.which("node")
NODE_TIMEOUT = 30  # seconds

#: The module's imports need a browser; ``outcomeHtml`` uses only ``escHtml``.
SCRIPT = r"""
globalThis.escHtml = (s) => String(s).replace(/&/g, '&amp;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');
const { readFileSync } = await import('node:fs');
const source = readFileSync(process.argv[1], 'utf8')
    .replace(/^import .*$/gm, '') + '\nexport { outcomeHtml };';
const { outcomeHtml } = await import(
    'data:text/javascript,' + encodeURIComponent(source));
process.stdout.write(JSON.stringify(
    outcomeHtml(JSON.parse(process.argv[2]))));
"""

pytestmark = pytest.mark.skipif(NODE is None, reason="needs Node")


def render(**changes) -> str:
    """Return the control's HTML for a concluded forecasting question."""
    row = {"id": 7, "discussion_method": "superforecasting",
           "status": "concluded", "outcome": "unresolved", **changes}
    done = subprocess.run(
        [NODE, "--input-type=module", "-e", SCRIPT, str(HISTORY),
         json.dumps(row)],
        capture_output=True, text=True, check=True, timeout=NODE_TIMEOUT)
    return json.loads(done.stdout)


def test_an_unresolved_question_offers_both_outcomes():
    shown = render()
    assert 'data-action="resolve-yes" data-id="7"' in shown
    assert 'data-action="resolve-no" data-id="7"' in shown


@pytest.mark.parametrize("recorded,other", [("yes", "no"), ("no", "yes")])
def test_a_recorded_outcome_can_still_be_corrected(recorded, other):
    shown = render(outcome=recorded)
    assert f"outcome: {recorded}" in shown
    assert f'data-action="resolve-{other}" data-id="7"' in shown
    assert f"resolve-{recorded}" not in shown


@pytest.mark.parametrize("changes", [
    {"status": "active"}, {"discussion_method": "delphi"}])
def test_other_rows_offer_nothing(changes):
    assert render(**changes) == ""
