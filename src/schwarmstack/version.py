"""Welche Version läuft: Anzeige unten rechts mit Link ins GitHub-Repo.

Die Version ist der Image-Tag des Deploys (`IMAGE_TAG`, steht in der `.env` und kommt über
`env_file` in den Container): `vX.Y.Z` für einen Release, `sha-<commit>` für einen Stand von `main`.
"""

import re

from django.conf import settings

REPO_URL = "https://github.com/northalpha/schwarmstack"

_RELEASE = re.compile(r"v\d+\.\d+\.\d+")
_STAND = re.compile(r"sha-([0-9a-f]{7,40})")


def describe(tag: str) -> dict[str, str]:
    """Beschriftung und Link zu einem Image-Tag; unbekannte Tags führen ins Repo."""
    if _RELEASE.fullmatch(tag):
        return {"label": tag, "url": f"{REPO_URL}/releases/tag/{tag}"}
    stand = _STAND.fullmatch(tag)
    if stand:
        return {"label": stand.group(1)[:7], "url": f"{REPO_URL}/commit/{stand.group(1)}"}
    return {"label": tag or "Entwicklung", "url": REPO_URL}


def context(request):
    return {"app_version": describe(settings.APP_VERSION)}
