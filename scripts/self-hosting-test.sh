#!/usr/bin/env bash
# Test des Compose-Wegs für das Self-Hosting (ADR 0011, #142, CI-Job „installer“).
#
#   scripts/self-hosting-test.sh                  # Image bauen, mit Garage starten, prüfen
#   IMAGE=name:tag scripts/self-hosting-test.sh   # ein schon gebautes Image nehmen
#
# Nimmt deploy/self-hosting/ wie ein Betreiber: .env.example nach .env kopieren, Werte
# eintragen, `docker compose up -d`. Geprüft wird: fehlende Pflichtwerte werden benannt, die
# Startseite lädt, die Anmeldung im Admin klappt, der Bucket ist erreichbar und CORS besteht den
# Preflight wie im Browser, und ein zweiter Lauf von `einrichten` ändert nichts.
# Ohne Zertifikat (SCHEMA=http://, Domain localhost). Braucht Docker und freie Ports 80 und 443.
set -euo pipefail
cd "$(dirname "$0")/.."
wurzel=$PWD

fehler() { echo "Fehler: $*" >&2; exit 1; }
schritt() { echo "==> $*"; }

docker info >/dev/null 2>&1 || fehler "Docker antwortet nicht."

if [[ -z ${IMAGE:-} ]]; then
  IMAGE=schwarmstack-installer-test
  schritt "Image bauen"
  docker build --tag "$IMAGE:test" .
fi
IMAGE_TAG=${IMAGE_TAG:-test}

ordner=$(mktemp -d)
cp "$wurzel"/deploy/self-hosting/{compose.yaml,compose.garage.yaml,Caddyfile,garage.toml,.env.example} "$ordner/"

aufraeumen() {
  status=$?
  if [[ $status -ne 0 && -f $ordner/.env ]]; then
    (cd "$ordner" && docker compose ps -a && docker compose logs --tail 60) >&2 || true
  fi
  (cd "$ordner" && docker compose down --volumes --remove-orphans) >/dev/null 2>&1 || true
  rm -rf "$ordner"
  exit "$status"
}
trap aufraeumen EXIT
cd "$ordner"

schritt "Ohne Geheimnisse nennt Compose, was fehlt"
grep -vE '^(DJANGO_SECRET_KEY|ADMIN_PATH)=' .env.example >.env
# Je nach Compose-Version nennt die Meldung einen oder alle fehlenden Werte.
if meldung=$(docker compose config --quiet 2>&1); then
  fehler "Compose startet ohne Geheimnisse, Pflichtwerte werden nicht geprüft."
fi
grep -q "fehlt in der .env" <<<"$meldung" || fehler "Die Meldung nennt keinen fehlenden Wert: $meldung"

schritt "Die Demo-Werte der Vorlage lehnt einrichten ab"
cp .env.example .env
if meldung=$(IMAGE=$IMAGE IMAGE_TAG=$IMAGE_TAG docker compose run --rm --no-deps -T einrichten </dev/null 2>&1); then
  fehler "einrichten läuft mit den Demo-Werten der Vorlage."
fi
grep -q "Demo-Wert" <<<"$meldung" || fehler "Die Meldung nennt den Demo-Wert nicht: $meldung"

schritt ".env aus der Vorlage ausfüllen (Garage, ohne Zertifikat)"
cp .env.example .env
passwort=$(od -An -tx1 -N12 /dev/urandom | tr -d ' \n')
setze() { # setze NAME WERT: ersetzt die (ggf. auskommentierte) Zeile der Vorlage
  grep -q "^#\{0,1\}$1=" .env || fehler "In .env.example fehlt $1."
  sed -i "s|^#\{0,1\}$1=.*|$1=$2|" .env
}
setze IMAGE "$IMAGE"
setze IMAGE_TAG "$IMAGE_TAG"
setze DOMAIN localhost
setze SCHEMA 'http://'
setze PUBLIC_ORIGIN http://localhost
setze DJANGO_SECRET_KEY "$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
setze ADMIN_PATH "$(od -An -tx1 -N6 /dev/urandom | tr -d ' \n')"
setze ADMIN_PASSWORD "$passwort"
setze S3_ENDPOINT_URL http://s3.localhost
setze S3_REGION garage
setze S3_ACCESS_KEY_ID "GK$(od -An -tx1 -N12 /dev/urandom | tr -d ' \n')"
setze S3_SECRET_ACCESS_KEY "$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
setze COMPOSE_FILE compose.yaml:compose.garage.yaml
setze GARAGE_RPC_SECRET "$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
setze GARAGE_ADMIN_TOKEN "$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
echo 'SUBMISSION_COOKIE_SECURE=0' >>.env
admin_pfad=$(sed -n 's/^ADMIN_PATH=//p' .env)
bucket=$(sed -n 's/^S3_BUCKET=//p' .env)

schritt "docker compose up -d"
docker compose up --detach

schritt "Auf /healthz warten"
bereit=
for _ in $(seq 1 60); do
  if [[ $(curl -fsS --max-time 5 http://localhost/healthz 2>/dev/null || true) == ok ]]; then bereit=1; break; fi
  sleep 2
done
[[ -n $bereit ]] || fehler "http://localhost/healthz antwortet nicht mit ok."

# preflight HERKUNFT METHODE [curl-Optionen]: OPTIONS wie der Browser, über Caddy zu Garage.
preflight() {
  local herkunft=$1 methode=$2
  shift 2
  curl -sS --max-time 10 --request OPTIONS --resolve s3.localhost:80:127.0.0.1 \
    --header "Origin: $herkunft" \
    --header "Access-Control-Request-Method: $methode" \
    --header "Access-Control-Request-Headers: content-type" \
    "$@" "http://s3.localhost/$bucket/cors-pruefung"
}

# erwarte CODE PFAD USER-AGENT: Antwort von Caddy auf diesen Abruf.
erwarte() {
  local status
  status=$(curl -sS --max-time 10 --output /dev/null --write-out '%{http_code}' \
    --user-agent "$3" "http://localhost$2")
  [[ $status == "$1" ]] || fehler "$2 als '$3': HTTP $status statt $1."
}

# KI-Crawler und Scanner werden abgewiesen, Suchmaschinen nicht.
bot_sperre() {
  erwarte 403 / 'Mozilla/5.0 (compatible; GPTBot/1.2)'
  erwarte 403 / 'Mozilla/5.0 (compatible; claudebot/1.0)'
  erwarte 200 / 'Mozilla/5.0 (compatible; Googlebot/2.1)'
  erwarte 200 /robots.txt 'GPTBot/1.2'
  erwarte 404 /wp-login.php 'Mozilla/5.0'
  erwarte 404 /.env 'Mozilla/5.0'
  local robots
  robots=$(curl -fsS --max-time 10 http://localhost/robots.txt)
  grep -qx 'User-agent: GPTBot' <<<"$robots" || fehler "robots.txt sperrt GPTBot nicht."
}

pruefen() {
  local status
  status=$(curl -sS --max-time 10 --output /dev/null --write-out '%{http_code}' http://localhost/)
  [[ $status == 200 ]] || fehler "Startseite antwortet HTTP $status statt 200."
  bot_sperre

  # Anmeldung im Admin wie der Browser (CSRF-Cookie, Formular), von innen über Caddy.
  docker compose exec -T -e PFAD="$admin_pfad" -e PASSWORT="$passwort" app python - \
    <"$ordner/admin-login.py" || fehler "Anmeldung im Admin schlägt fehl."

  local methode kopf
  for methode in POST PUT GET DELETE; do
    kopf=$(preflight http://localhost "$methode" --include)
    grep -qi '^HTTP/[0-9.]* 200' <<<"$kopf" || fehler "Preflight $methode: $(head -n1 <<<"$kopf")"
    grep -qi '^access-control-allow-origin: http://localhost' <<<"$kopf" \
      || fehler "Preflight $methode: Access-Control-Allow-Origin fehlt oder passt nicht."
  done
  status=$(preflight http://fremd.example PUT --output /dev/null --write-out '%{http_code}')
  [[ $status == 403 ]] || fehler "Preflight einer fremden Herkunft: HTTP $status statt 403."

  docker compose exec -T app python manage.py shell -c \
    "from storage import get_storage; get_storage().ensure_reachable(); print('bucket-ok')" \
    </dev/null | tail -n 1 | grep -qx bucket-ok || fehler "Bucket '$bucket' ist nicht erreichbar."
}

# Anmeldung im Admin wie der Browser (CSRF-Cookie, Formular), von innen über Caddy.
cat >"$ordner/admin-login.py" <<'PYTHON'
import os, re, urllib.error, urllib.parse, urllib.request

class KeineUmleitung(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

opener = urllib.request.build_opener(KeineUmleitung)
login = f"http://caddy/{os.environ['PFAD']}/login/"
kopf = {"Host": "localhost"}
antwort = opener.open(urllib.request.Request(login, headers=kopf))
cookie = re.search(r"csrftoken=([^;]+)", antwort.headers["Set-Cookie"])[1]
daten = urllib.parse.urlencode({
    "username": "betreiber", "password": os.environ["PASSWORT"], "csrfmiddlewaretoken": cookie,
}).encode()
try:
    opener.open(urllib.request.Request(login, daten, {**kopf, "Cookie": f"csrftoken={cookie}"}))
    raise SystemExit("keine Weiterleitung nach der Anmeldung")
except urllib.error.HTTPError as e:
    if e.code != 302:
        raise SystemExit(f"Anmeldung: HTTP {e.code}")
print("Anmeldung ok")
PYTHON

schritt "Ohne Aktion ist die Seite noch nicht bereit (503), mit Aktion lädt sie"
status=$(curl -sS --max-time 10 --output /dev/null --write-out '%{http_code}' http://localhost/)
[[ $status == 503 ]] || fehler "Startseite ohne Aktion: HTTP $status statt 503."
# Im Betrieb legen die Betreiber die Aktion im Admin an (tests/test_admin_aktion.py); hier genügt
# der Befehl, der dieselbe Aktion anlegt.
docker compose exec -T app python manage.py campaign --object "M 101" \
  --starts-at "$(date -u -d '-1 day' +%Y-%m-%dT%H:%M:%S+00:00)" \
  --ends-at "$(date -u -d '+30 days' +%Y-%m-%dT%H:%M:%S+00:00)" \
  --quota-gib 5 --global-cap-gib 100 </dev/null

schritt "Prüfen: Startseite, Admin-Anmeldung, Bucket, CORS-Preflight"
pruefen

zustand() {
  # Was ein zweiter Lauf nicht ändern darf: Betreiber-Konten und die Einrichtung von Garage.
  docker compose run --rm --no-deps -T einrichten python manage.py shell -c "
from django.contrib.auth import get_user_model as g
from storage.garage import GarageAdmin
import os
a = GarageAdmin(os.environ['GARAGE_ADMIN_URL'], os.environ['GARAGE_ADMIN_TOKEN'])
print('konten', g().objects.count(), 'layout', a.call('GetClusterLayout')['version'],
      'buckets', len(a.call('ListBuckets')))" </dev/null | tail -n 1
}

schritt "Zustand nach dem ersten Start merken"
vorher=$(zustand)
echo "$vorher"
[[ $vorher == "konten 1 layout 1 buckets 1" ]] || fehler "Erwartet: konten 1 layout 1 buckets 1."

schritt "Zweiter Lauf von einrichten (und docker compose up -d)"
docker compose run --rm --no-deps -T einrichten </dev/null
docker compose up --detach
nachher=$(zustand)
if [[ $vorher != "$nachher" ]]; then
  fehler "Der zweite Lauf hat etwas geändert: '$vorher' wurde zu '$nachher'."
fi
pruefen

schritt "Test des Self-Hostings bestanden"
