"""Die Bot-Sperre steht in beiden Caddyfiles und bleibt gleich."""

import re
from pathlib import Path

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def _block(pfad: Path) -> str:
    treffer = re.search(r"^\(ohne-bots\) \{\n.*?^\}\n", pfad.read_text(), re.MULTILINE | re.DOTALL)
    assert treffer, pfad
    assert "\timport ohne-bots\n" in pfad.read_text(), pfad
    return treffer[0]


def test_beide_caddyfiles_sperren_dieselben_bots():
    assert _block(DEPLOY / "Caddyfile") == _block(DEPLOY / "self-hosting" / "Caddyfile")
