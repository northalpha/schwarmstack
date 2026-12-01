from django.apps import AppConfig


class SchwarmstackConfig(AppConfig):
    name = "schwarmstack"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from . import theme

        theme.validate()
