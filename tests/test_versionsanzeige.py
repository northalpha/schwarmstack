"""Die laufende Version steht unten rechts mit einem Link ins GitHub-Repo."""

import pytest

REPO = "https://github.com/northalpha/schwarmstack"


def footer(client):
    response = client.get("/datenschutz/")
    assert response.status_code == 200
    return response.content.decode()


@pytest.mark.django_db
def test_release_verlinkt_auf_den_github_release(client, settings):
    settings.APP_VERSION = "v0.4.0"
    html = footer(client)
    assert f'<a href="{REPO}/releases/tag/v0.4.0">v0.4.0</a>' in html


@pytest.mark.django_db
def test_stand_von_main_verlinkt_auf_den_commit(client, settings):
    settings.APP_VERSION = "sha-d412146e0a3b5c7f9d1e2a4b6c8d0f1a2b3c4d5e"
    html = footer(client)
    assert f'<a href="{REPO}/commit/d412146e0a3b5c7f9d1e2a4b6c8d0f1a2b3c4d5e">d412146</a>' in html


@pytest.mark.django_db
@pytest.mark.parametrize("version", ["", "lokal"])
def test_ohne_bekannte_version_bleibt_der_link_ins_repo(client, settings, version):
    settings.APP_VERSION = version
    html = footer(client)
    assert f'<a href="{REPO}">' in html
    assert "/releases/tag/" not in html
    assert "/commit/" not in html
