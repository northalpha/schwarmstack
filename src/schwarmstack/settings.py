"""Settings, alles aus der Umgebung."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR.parent / "var"))
# SQLite legt die Datenbankdatei an, aber nicht das Verzeichnis darüber.
DATA_DIR.mkdir(parents=True, exist_ok=True)


def env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str) -> list[str]:
    return [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]


DEBUG = env_bool("DEBUG")

# Ohne gesetzten Schlüssel startet die App nur im Debug-Modus (lokale Entwicklung, Tests).
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError("DJANGO_SECRET_KEY ist nicht gesetzt")
    SECRET_KEY = "nur-fuer-die-entwicklung"  # noqa: S105

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS") or (["localhost", "127.0.0.1"] if DEBUG else [])
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    # Admin nur für Betreiber, ohne Autodiscover: eigene Site in schwarmstack.operator_site.
    "django.contrib.admin.apps.SimpleAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "schwarmstack",
    "storage",
    "submissions",
]

MIDDLEWARE = [
    # Ganz außen: CSP, X-Frame-Options und Permissions-Policy auch auf Fehlerantworten.
    "schwarmstack.security_headers.SecurityHeadersMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Statische Dateien aus der App selbst, ohne eigenen Webserver im Container.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "schwarmstack.urls"
WSGI_APPLICATION = "schwarmstack.wsgi.application"

# Aussehen anpassen (ADR 0016, schwarmstack/theme.py): Farben und Name aus der Umgebung, dazu ein
# Ordner mit theme.css, Logo, Schriften und eigenen Templates. Beides ist optional.
THEME_DIR = Path(os.environ.get("THEME_DIR", DATA_DIR / "theme"))
THEME_NAME = os.environ.get("THEME_NAME", "").strip()
THEME_ACCENT = os.environ.get("THEME_ACCENT", "").strip()
THEME_BG = os.environ.get("THEME_BG", "").strip()
THEME_FG = os.environ.get("THEME_FG", "").strip()
THEME_MUTED = os.environ.get("THEME_MUTED", "").strip()

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        # Der Theme-Ordner steht vor den Templates der App und ersetzt sie bei gleichem Namen.
        "DIRS": [THEME_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "schwarmstack.version.context",
                "schwarmstack.theme.context",
            ]
        },
    }
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "db.sqlite3",
        "OPTIONS": {
            "transaction_mode": "IMMEDIATE",
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
        },
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Passwort-Regeln für die Konten der Betreiber (`createsuperuser`, `changepassword`). Der Admin ist
# nur durch Passwort und Login-Bremse geschützt, darum mindestens 12 Zeichen.
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "de"
TIME_ZONE = "Europe/Berlin"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
# Im Image liegen die gesammelten Dateien außerhalb des Datenverzeichnisses.
STATIC_ROOT = Path(os.environ.get("STATIC_ROOT", DATA_DIR / "static"))
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    # Dateinamen mit Hash, damit Browser sie dauerhaft zwischenspeichern dürfen.
    "staticfiles": {"BACKEND": "schwarmstack.staticfiles.StaticFilesStorage"},
}

# Zugang zur Submission nur über ein signiertes Cookie (ADR 0002).
SUBMISSION_COOKIE_SECURE = env_bool("SUBMISSION_COOKIE_SECURE", not DEBUG)
# Aktuelle Fassung des Hinweistextes, auf die sich neue Einwilligungen beziehen
# (`Consent.text_version`).
# Zu jeder Fassung gibt es einen Datenschutzhinweis (submissions/datenschutz/<Fassung>.html).
CONSENT_TEXT_VERSION = os.environ.get("CONSENT_TEXT_VERSION", "2026-11-25-2")
# Kontaktadresse im Datenschutzhinweis für Fragen, Widerruf und Löschung; Pflicht in Produktion.
PRIVACY_CONTACT = os.environ.get("PRIVACY_CONTACT", "")
# Verantwortliche Stelle und Hoster im Datenschutzhinweis (ADR 0011). Die Namen stehen so, wie sie
# in den Satz passen, ohne Artikel (z. B. "DZVF", "Hetzner Online GmbH"); der Text setzt ihn.
# Fehlt eine Angabe, warnt der Admin und der Hinweis erscheint nicht (submissions/privacy.py).
OPERATOR_NAME = os.environ.get("OPERATOR_NAME", "")
OPERATOR_ADDRESS = os.environ.get("OPERATOR_ADDRESS", "")
HOSTER_NAME = os.environ.get("HOSTER_NAME", "")
HOSTER_ADDRESS = os.environ.get("HOSTER_ADDRESS", "")

# Speicher für Master (ADR 0005): "local" (lokale Platte) oder später "s3".
STORAGE_BACKEND = os.environ.get("STORAGE_BACKEND", "local")
STORAGE_LOCAL_DIR = Path(os.environ.get("STORAGE_LOCAL_DIR", DATA_DIR / "storage"))
# S3 (nur bei STORAGE_BACKEND=s3). Zugangsdaten kommen aus der Umgebung, nie aus dem Repo.
S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "")
S3_BUCKET = os.environ.get("S3_BUCKET", "")
S3_REGION = os.environ.get("S3_REGION", "")
S3_ACCESS_KEY_ID = os.environ.get("S3_ACCESS_KEY_ID", "")
S3_SECRET_ACCESS_KEY = os.environ.get("S3_SECRET_ACCESS_KEY", "")
# "virtual" (Bucket im Hostnamen, z. B. Hetzner) oder "path" (Bucket im Pfad, z. B. Garage lokal)
S3_ADDRESSING_STYLE = os.environ.get("S3_ADDRESSING_STYLE", "virtual")
if STORAGE_BACKEND == "s3" and not S3_BUCKET:
    raise RuntimeError("S3_BUCKET ist nicht gesetzt")
# Gültigkeit signierter Links für einzelne S3-Anfragen.
UPLOAD_LINK_SECONDS = int(os.environ.get("UPLOAD_LINK_SECONDS", 900))

# Admin für die Betreiber: Pfad aus der Umgebung, damit automatisierte Angriffe ihn nicht auf
# Anhieb finden. In Produktion ohne Standardwert.
ADMIN_PATH = os.environ.get("ADMIN_PATH", "").strip().strip("/")
if not ADMIN_PATH:
    if not DEBUG:
        raise RuntimeError("ADMIN_PATH ist nicht gesetzt")
    ADMIN_PATH = "betrieb"
# Anmeldung am Admin: höchstens so viele Fehlversuche je IP im Zeitfenster.
LOGIN_ATTEMPTS_MAX = int(os.environ.get("LOGIN_ATTEMPTS_MAX", 5))
LOGIN_ATTEMPTS_WINDOW_SECONDS = int(os.environ.get("LOGIN_ATTEMPTS_WINDOW_SECONDS", 15 * 60))
# IP-Hashes bleiben höchstens eine Stunde (Datenschutzhinweis); ein längeres Fenster ginge nicht.
if LOGIN_ATTEMPTS_WINDOW_SECONDS > 3600:
    raise RuntimeError("LOGIN_ATTEMPTS_WINDOW_SECONDS darf höchstens 3600 sein")
# Hinter Caddy ist REMOTE_ADDR der Proxy; die IP der Anfrage steht dann als letzter Eintrag in
# X-Forwarded-For. Nur einschalten, wenn die App ausschließlich hinter dem Proxy erreichbar ist.
TRUST_X_FORWARDED_FOR = env_bool("TRUST_X_FORWARDED_FOR", not DEBUG)
# Community-Zahlen (/zahlen.json, ADR 0009): Ursprünge der Community-Seite für CORS, kommagetrennt;
# "*" erlaubt alle (nur Staging), leer sendet keinen CORS-Header. Cache je Gunicorn-Worker.
COMMUNITY_ORIGINS = env_list("COMMUNITY_ORIGINS")
COMMUNITY_CACHE_SECONDS = int(os.environ.get("COMMUNITY_CACHE_SECONDS", 10))
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
# Laufende Version (Fußzeile): der Image-Tag des Deploys, leer außerhalb eines Images.
APP_VERSION = os.environ.get("IMAGE_TAG", "")
# Betriebsmeldungen per Mail (ADR 0007): Empfänger kommagetrennt, SMTP aus der Umgebung.
OPERATOR_EMAILS = env_list("OPERATOR_EMAILS")
# EMAIL_* heißen bewusst weiter so (Betrieb unverändert); Django 6.1 liest sie aus MAILERS.
MAILERS = {
    "default": {
        "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
        "OPTIONS": {
            "host": os.environ.get("EMAIL_HOST", "localhost"),
            "port": int(os.environ.get("EMAIL_PORT", 587)),
            "username": os.environ.get("EMAIL_HOST_USER", ""),
            "password": os.environ.get("EMAIL_HOST_PASSWORD", ""),
            "use_tls": env_bool("EMAIL_USE_TLS", True),
            "timeout": 20,
        },
    },
}
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "schwarmstack@localhost")
SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True

# TLS terminiert vor der App (Caddy); Caddy setzt X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
# Content-Security-Policy nur melden statt durchsetzen (schwarmstack/security_headers.py); nur
# zum Zurückstellen, falls eine neue Seite die Policy verletzt.
CSP_REPORT_ONLY = env_bool("CSP_REPORT_ONLY")
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_HTTPONLY = True
SECURE_HSTS_SECONDS = int(os.environ.get("HSTS_SECONDS", "0"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = SECURE_HSTS_SECONDS > 0
SECURE_SSL_REDIRECT = False  # Weiterleitung macht der Proxy
# W008: die Weiterleitung auf HTTPS macht der Proxy. W004: HSTS ist ohne HSTS_SECONDS aus (lokal,
# Staging). W021: Preload lässt sich kaum zurücknehmen; das entscheiden die Betreiber bewusst.
SILENCED_SYSTEM_CHECKS = ["security.W008", "security.W021"] + (
    ["security.W004"] if SECURE_HSTS_SECONDS == 0 else []
)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}
