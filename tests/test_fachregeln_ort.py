"""Views, API und Admin schreiben nichts selbst: Schreibzugriffe liegen in services/masters.

Mechanischer Teil der Regel „Wo Fachverhalten liegt“ in CODING_STANDARDS.md. Ob eine
Bedingung („darf das jetzt?“) Fachverhalten ist, bleibt ein Urteil im Review.
"""

import ast
from pathlib import Path

import pytest

SUBMISSIONS = Path(__file__).parent.parent / "src" / "submissions"
OBERFLAECHEN = ["views.py", "api.py", "admin.py"]
SCHREIBEND = {
    "save",
    "update",
    "delete",
    "create",
    "get_or_create",
    "update_or_create",
    "bulk_create",
    "bulk_update",
}
# Fachmodule: `masters.delete(…)` ist ein Aufruf der Regel, kein Schreibzugriff der Oberfläche.
FACHMODULE = {"services", "masters", "einwilligung"}
# (Datei, Zeile) mit begründeter Ausnahme; leer lassen, solange es geht.
AUSNAHMEN: set[tuple[str, int]] = set()


@pytest.mark.parametrize("datei", OBERFLAECHEN)
def test_oberflaechen_schreiben_nicht_selbst(datei):
    baum = ast.parse((SUBMISSIONS / datei).read_text())
    treffer = [
        f"{datei}:{knoten.lineno} .{knoten.func.attr}()"
        for knoten in ast.walk(baum)
        if isinstance(knoten, ast.Call)
        and isinstance(knoten.func, ast.Attribute)
        and knoten.func.attr in SCHREIBEND
        and not (isinstance(knoten.func.value, ast.Name) and knoten.func.value.id in FACHMODULE)
        and (datei, knoten.lineno) not in AUSNAHMEN
    ]
    assert not treffer, (
        "Schreibzugriff in der Oberfläche; die Regel gehört nach services.py, masters.py oder "
        "einwilligung.py "
        "(CODING_STANDARDS.md, „Wo Fachverhalten liegt“): " + ", ".join(treffer)
    )


def _kette(knoten) -> set[str]:
    """Namen und Attribute einer Aufrufkette wie `submission.consents.filter(…).update`."""
    namen = set()
    while True:
        if isinstance(knoten, ast.Call):
            knoten = knoten.func
        elif isinstance(knoten, ast.Attribute):
            namen.add(knoten.attr)
            knoten = knoten.value
        elif isinstance(knoten, ast.Name):
            namen.add(knoten.id)
            return namen
        else:
            return namen


def test_nur_einwilligung_aendert_einwilligungen():
    """Consent-Zeilen ändert allein `einwilligung.py` (Issue #200)."""
    treffer = []
    for datei in sorted(SUBMISSIONS.glob("*.py")):
        if datei.name == "einwilligung.py":
            continue
        for knoten in ast.walk(ast.parse(datei.read_text())):
            if (
                isinstance(knoten, ast.Call)
                and isinstance(knoten.func, ast.Attribute)
                and knoten.func.attr in SCHREIBEND
                and _kette(knoten.func.value) & {"Consent", "consents"}
            ):
                treffer.append(f"{datei.name}:{knoten.lineno} .{knoten.func.attr}()")
    assert not treffer, "Einwilligungen ändert nur einwilligung.py: " + ", ".join(treffer)


ZEITFENSTER_DER_HANDLUNGEN = {"PARTICIPANT_CHANGE", "OPERATOR_CORRECT"}


@pytest.mark.parametrize("datei", OBERFLAECHEN)
def test_oberflaechen_fragen_handlungen_nicht_selbst_das_zeitfenster(datei):
    """Ob eine Handlung geht, sagt `handlungen`; die Oberflächen fragen nicht vorab `window`
    (Issue #201)."""
    treffer = [
        f"{datei}:{knoten.lineno}"
        for knoten in ast.walk(ast.parse((SUBMISSIONS / datei).read_text()))
        if isinstance(knoten, ast.Attribute)
        and knoten.attr in ZEITFENSTER_DER_HANDLUNGEN
        and _kette(knoten.value) & {"Action", "window"}
    ]
    assert not treffer, "Zeitfenster einer Handlung in der Oberfläche: " + ", ".join(treffer)


def test_admin_protokolliert_nur_ueber_protokoll():
    """Alle Protokolleinträge laufen über `protokoll.log`, nicht über Djangos `log_change`."""
    quelle = (SUBMISSIONS / "admin.py").read_text()
    assert "self.log_change(" not in quelle
    assert "details_logged" not in quelle
