"""Fehlerwege von deploy/demo/setup.sh (Ticket #100, ADR 0011).

Der Lauf mit Docker, Garage und Caddy gehört zum Installer-Test der CI (#105). Hier stehen nur
die Wege, die vor dem ersten Docker-Aufruf enden und nichts anfassen, und die Trennung von den
Dateien der Betreiber.
"""

import subprocess
from pathlib import Path

SELF_HOSTING = Path(__file__).resolve().parent.parent / "deploy" / "demo"
SETUP = SELF_HOSTING / "setup.sh"
KEINE_ANGABEN = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/nonexistent",
}


def setup(*args, env=None):
    return subprocess.run(  # noqa: S603  # festes Skript im Repo
        [str(SETUP), *args],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env={**KEINE_ANGABEN, **(env or {})},
        timeout=60,
        check=False,
    )


def test_hilfe_nennt_aufruf_und_probemodus():
    ergebnis = setup("--hilfe")
    assert ergebnis.returncode == 0
    assert "./setup.sh --lokal" in ergebnis.stdout


def test_unbekannte_option_bricht_ab():
    ergebnis = setup("--foo")
    assert ergebnis.returncode == 1
    assert "Unbekannte Option: --foo" in ergebnis.stderr


def test_ohne_angaben_nennt_es_alle_fehlenden_variablen():
    # Weder Release-Tag noch IMAGE_TAG nötig: Das Image kommt aus dem Checkout.
    ergebnis = setup()
    assert ergebnis.returncode == 1
    for name in (
        "DOMAIN",
        "OPERATOR_EMAILS",
        "OPERATOR_NAME",
        "OPERATOR_ADDRESS",
        "HOSTER_NAME",
        "HOSTER_ADDRESS",
        "PRIVACY_CONTACT",
    ):
        assert name in ergebnis.stderr


def test_ungueltige_domain_wird_abgelehnt():
    angaben = {
        name: "x"
        for name in (
            "OPERATOR_EMAILS",
            "OPERATOR_NAME",
            "OPERATOR_ADDRESS",
            "HOSTER_NAME",
            "HOSTER_ADDRESS",
            "PRIVACY_CONTACT",
        )
    }
    ergebnis = setup(env={"IMAGE_TAG": "lokal", "DOMAIN": "https://upload.example.org/", **angaben})
    assert ergebnis.returncode == 1
    assert "keine Domain" in ergebnis.stderr


def test_compose_der_betreiber_bleibt_getrennt():
    assert "garage" not in (SELF_HOSTING.parent / "compose.yaml").read_text()
    assert "garage" not in (SELF_HOSTING.parent / "Caddyfile").read_text()
