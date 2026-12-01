"""Admin der Betreiber: Aktion pflegen, Submissions und Master ansehen und ändern (Ticket #29).

Löschung, Widerruf und Master löschen sind Fachverhalten (`services`); der Admin fragt nach,
löst sie aus; das Protokoll (Djangos `LogEntry`) schreiben die Operationen selbst.
"""

import dataclasses
from decimal import ROUND_HALF_UP, Decimal

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Prefetch, Q
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import filesizeformat, truncatechars
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.decorators import method_decorator
from django.utils.html import format_html, format_html_join
from django.views.decorators.http import require_http_methods

from schwarmstack.models import ProtocolEntry
from schwarmstack.operator_site import site
from storage import get_storage

from . import delivery, export, exposure, services, uploads, window
from .models import Campaign, Consent, Master, Submission

# -- Aktion --------------------------------------------------------------------


GIB = 1024**3
MIB = 1024**2


class SizeField(forms.DecimalField):
    """Größe in GiB oder MiB im Formular, in Bytes im Modell (wie `manage.py campaign`)."""

    def __init__(self, *, unit: int, **kwargs):
        self.unit = unit
        kwargs.setdefault("localize", True)
        super().__init__(**kwargs)

    def prepare_value(self, value):
        if isinstance(value, int):
            # Ganze Zahlen ohne Nachkommastellen zeigen, sonst so genau wie nötig.
            value = (Decimal(value) / self.unit).normalize()
            return value.quantize(Decimal(1)) if value == value.to_integral() else value
        return value

    def to_python(self, value):
        value = super().to_python(value)
        if value is None:
            return None
        return int((value * self.unit).to_integral_value(rounding=ROUND_HALF_UP))

    def validate(self, value):
        forms.Field.validate(self, value)
        if value is not None and value <= 0:
            raise forms.ValidationError("Die Größe muss größer als 0 sein.", code="min_value")

    def run_validators(self, value):
        # Die Validatoren der DecimalField prüfen Stellen einer Dezimalzahl, hier steht Bytes.
        pass


class CampaignForm(forms.ModelForm):
    quota = SizeField(unit=GIB, label="Quote je Submission (GiB)")
    global_cap = SizeField(unit=GIB, label="Gesamtgrenze (GiB)")
    max_master_size = SizeField(unit=MIB, label="Höchstgröße je Master (MiB)")

    class Meta:
        model = Campaign
        fields = [
            "object_name",
            "starts_at",
            "ends_at",
            "grace_period",
            "quota",
            "global_cap",
            "max_master_size",
        ]

    # Ende nach Beginn prüft `Campaign.clean()`, das die ModelForm selbst aufruft.
    def clean_global_cap(self):
        global_cap = self.cleaned_data["global_cap"]
        uploads.check_global_cap(global_cap)
        return global_cap


@admin.register(Campaign, site=site)
class CampaignAdmin(admin.ModelAdmin):
    """Genau eine Aktion (ADR 0004): anlegen nur, solange es keine gibt; nie löschen."""

    form = CampaignForm
    fields = [
        "object_name",
        "starts_at",
        "ends_at",
        "grace_period",
        "quota",
        "global_cap",
        "max_master_size",
        "current_usage",
    ]

    def has_add_permission(self, request):
        return Campaign.current() is None and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        readonly = ["current_usage"]
        if obj is not None and window.is_frozen(obj):
            # Nach dem endgültigen Export ändert niemand mehr etwas (ADR 0008).
            return self.fields
        if obj is not None and window.stage(obj) is not window.Stage.BEFORE:
            # Nach dem Start soll niemand versehentlich die laufende Aktion verbiegen.
            readonly += ["object_name", "starts_at"]
        return readonly

    @admin.display(description="Belegung")
    def current_usage(self, obj):
        return filesizeformat(uploads.usage(Master.objects.all()).total)

    def changelist_view(self, request, extra_context=None):
        campaign = Campaign.current()
        if campaign is None:
            return super().changelist_view(request, extra_context)
        return redirect("operator:submissions_campaign_change", campaign.pk)

    # -- Export (Ticket #34, ADR 0008) -------------------------------------------

    def get_urls(self):
        view = self.admin_site.admin_view
        return [
            path("<int:pk>/export/", view(self.export_view), name="submissions_campaign_export"),
            path(
                "<int:pk>/export/manifest.json",
                view(self.manifest_view),
                name="submissions_campaign_export_manifest",
            ),
            path(
                "<int:pk>/export/download-liste.txt",
                view(self.download_list_view),
                name="submissions_campaign_export_download_list",
            ),
            path(
                "<int:pk>/export/endgueltig/",
                view(self.finalize_view),
                name="submissions_campaign_export_finalize",
            ),
            *super().get_urls(),
        ]

    def _campaign(self, request, pk):
        if not self.has_change_permission(request):
            raise Http404
        return get_object_or_404(Campaign, pk=pk)

    def export_view(self, request, pk):
        campaign = self._campaign(request, pk)
        return TemplateResponse(
            request,
            "admin/submissions/campaign/export.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.opts,
                "original": campaign,
                "title": "Export",
                "refusal": export.may_finalize(campaign),
                "links_available": export.links_available(campaign),
                "days_left": export.days_left(campaign),
                "amended": Submission.objects.filter(amended_at__isnull=False).order_by(
                    "amended_at"
                ),
            },
        )

    def manifest_view(self, request, pk):
        campaign = self._campaign(request, pk)
        if window.stage(campaign) is window.Stage.DELETED:
            raise Http404
        links = campaign.is_exported
        try:
            data = export.manifest(campaign, links=links)
        except export.ExportError:  # Löschfrist abgelaufen: keine Links mehr
            raise Http404 from None
        if links:
            self.log_change(request, campaign, "Links für den endgültigen Export ausgestellt")
        else:
            self.log_change(request, campaign, "Vorläufiger Export erstellt")
        response = JsonResponse(data, json_dumps_params={"ensure_ascii": False, "indent": 2})
        kind = "endgueltig" if links else "vorlaeufig"
        response["Content-Disposition"] = f'attachment; filename="manifest-{kind}.json"'
        return response

    def download_list_view(self, request, pk):
        campaign = self._campaign(request, pk)
        if not export.links_available(campaign):
            raise Http404
        text = export.download_list(export.manifest(campaign, links=True))
        self.log_change(
            request, campaign, "Links für den endgültigen Export ausgestellt (Download-Liste)"
        )
        response = HttpResponse(text, content_type="text/plain; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="download-liste.txt"'
        return response

    @method_decorator(require_http_methods(["GET", "POST"]))
    def finalize_view(self, request, pk):
        campaign = self._campaign(request, pk)
        export_url = reverse("operator:submissions_campaign_export", args=[campaign.pk])
        refusal = export.may_finalize(campaign)
        if refusal:
            self.message_user(request, refusal, messages.ERROR)
            return HttpResponseRedirect(export_url)
        if request.method == "POST":
            try:
                export.finalize(campaign)
            except export.ExportError as exc:
                self.message_user(request, str(exc), messages.ERROR)
            else:
                self.log_change(request, campaign, "Endgültiger Export ausgelöst")
                self.message_user(
                    request,
                    "Endgültiger Export ausgelöst. Die Löschfrist läuft 30 Tage.",
                    messages.SUCCESS,
                )
            return HttpResponseRedirect(export_url)
        return TemplateResponse(
            request,
            "admin/submissions/campaign/confirm_export.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.opts,
                "original": campaign,
                "title": "Endgültigen Export auslösen",
                "cancel_url": export_url,
            },
        )


# -- Submissions ---------------------------------------------------------------


def _with_masters(**condition):
    return Master.objects.filter(**condition).values("submission")


class ChannelFilter(admin.SimpleListFilter):
    title = "Kanal"
    parameter_name = "kanal"

    def lookups(self, request, model_admin):
        return Master.Channel.choices

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(
                pk__in=_with_masters(channel=self.value(), state=Master.State.ACCEPTED)
            )
        return queryset


class _YesNoFilter(admin.SimpleListFilter):
    def lookups(self, request, model_admin):
        return [("ja", "ja"), ("nein", "nein")]

    def condition(self) -> Q:
        raise NotImplementedError

    def queryset(self, request, queryset):
        if self.value() == "ja":
            return queryset.filter(self.condition())
        if self.value() == "nein":
            return queryset.exclude(self.condition())
        return queryset


class DuplicatesFilter(_YesNoFilter):
    title = "hat Dubletten"
    parameter_name = "dubletten"

    def condition(self):
        return Q(pk__in=_with_masters(state=Master.State.ACCEPTED, duplicate_of__isnull=False))


class RejectionsFilter(_YesNoFilter):
    title = "hat Ablehnungen"
    parameter_name = "ablehnungen"

    def condition(self):
        return Q(pk__in=_with_masters(state=Master.State.REJECTED))


class AmendedFilter(_YesNoFilter):
    title = "Nachtrag"
    parameter_name = "nachtrag"

    def condition(self):
        return Q(amended_at__isnull=False)


class DeletedFilter(_YesNoFilter):
    title = "gelöscht"
    parameter_name = "geloescht"

    def condition(self):
        return Q(deleted_at__isnull=False)


def _change_url(submission_id):
    return reverse("operator:submissions_submission_change", args=[submission_id])


def _master_size(master):
    return filesizeformat(master.size or master.declared_size)


class MasterInline(admin.TabularInline):
    model = Master
    fk_name = "submission"
    extra = 0
    can_delete = False
    fields = [
        "channel",
        "original_name",
        "size_display",
        "state",
        "rejection_reason",
        "sha256",
        "duplicate_link",
        "actions_links",
    ]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Größe")
    def size_display(self, master):
        return _master_size(master)

    @admin.display(description="Dublette von")
    def duplicate_link(self, master):
        original = master.duplicate_of
        if original is None:
            return "–"
        url = _change_url(original.submission_id)
        return format_html('<a href="{}">{}</a>', url, original.submission.reference)

    @admin.display(description="Aktionen")
    def actions_links(self, master):
        links = []
        if master.state == Master.State.ACCEPTED:
            links.append((_master_url("download", master), "Herunterladen"))
            links.append(
                (
                    reverse("operator:submissions_master_change", args=[master.pk]),
                    "Belichtungsangaben",
                )
            )
        if master.state in services.DELETABLE and window.allowed(window.Action.OPERATOR_CORRECT):
            links.append((_master_url("delete", master), "Löschen …"))
        return format_html_join(" · ", '<a href="{}">{}</a>', links) or "–"


class ConsentInline(admin.TabularInline):
    """Einwilligungen sind nicht änderbar. Betreiber erteilen keine, sie vermerken nur den
    Widerruf der Namensnennung oder des Equipment-Fotos; wer die Nutzung im Projekt nicht mehr
    will, löscht die Submission."""

    model = Consent
    extra = 0
    can_delete = False
    # Je Zweck können mehrere stehen (widerrufene und eine gültige): nach Zeitpunkt der Erteilung.
    ordering = ["kind", "granted_at", "pk"]
    fields = ["kind", "granted_at", "text_version", "revoked_at", "revoke_link"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="")
    def revoke_link(self, consent):
        if consent.revoked_at is not None or consent.kind not in services.REVOCABLE:
            return "–"
        url = reverse(
            "operator:submissions_submission_consent_revoke",
            args=[consent.submission_id, consent.pk],
        )
        return format_html('<a href="{}">Widerruf vermerken …</a>', url)


def _master_url(action, master):
    return reverse(
        f"operator:submissions_submission_master_{action}",
        args=[master.submission_id, master.public_id],
    )


def _photo_url(action, submission):
    return reverse(f"operator:submissions_submission_{action}", args=[submission.pk])


@admin.register(Submission, site=site)
class SubmissionAdmin(admin.ModelAdmin):
    change_form_template = "admin/submissions/submission/change_form.html"
    search_fields = ["reference", "credit_name"]
    list_display = [
        "reference",
        "credit_display",
        "setup_short",
        "master_count",
        "channels",
        "used_display",
        "has_duplicates",
        "is_deleted",
        "created_at",
    ]
    list_filter = [
        ChannelFilter,
        DuplicatesFilter,
        RejectionsFilter,
        DeletedFilter,
        AmendedFilter,
    ]
    inlines = [MasterInline, ConsentInline]
    fields = [
        "reference",
        "credit_name",
        "setup_description",
        "equipment_photo_display",
        "created_at",
        "merged_display",
        "deleted_at",
        "deleted_by",
        "amended_at",
    ]

    def get_queryset(self, request):
        accepted = Q(masters__state=Master.State.ACCEPTED)
        return (
            super()
            .get_queryset(request)
            .annotate(
                n_accepted=Count("masters", filter=accepted),
                n_duplicates=Count(
                    "masters", filter=accepted & Q(masters__duplicate_of__isnull=False)
                ),
                used=uploads.submission_usage(),
            )
            .prefetch_related(
                Prefetch(
                    "masters",
                    queryset=Master.objects.filter(state=Master.State.ACCEPTED),
                    to_attr="accepted_masters",
                )
            )
        )

    def save_model(self, request, obj, form, change):
        if change and form.changed_data and not window.allowed(window.Action.OPERATOR_CORRECT):
            raise PermissionDenied(window.refusal(window.Action.OPERATOR_CORRECT))
        if change and form.changed_data:
            # Gespeichert wird über das Fachverhalten; `credit_name` fehlt im Formular, wenn die
            # Submission keine gültige Einwilligung zur Namensnennung hat.
            request.details_logged = services.update_details(
                obj,
                actor=services.Operator(request.user),
                setup_description=obj.setup_description,
                credit_name=obj.credit_name if "credit_name" in form.fields else None,
            )

    def log_change(self, request, obj, message):
        """Das Protokoll zu den Angaben schreibt `services.update_details` selbst; Django
        soll es nicht noch einmal anlegen. Andere Einträge (Download, Löschung) bleiben."""
        if getattr(request, "details_logged", False) and obj.pk:
            request.details_logged = False
            return
        super().log_change(request, obj, message)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False  # Die Löschung hat ihre eigene Seite (services.delete_submission).

    def get_fields(self, request, obj=None):
        if obj is not None and not obj.publishes_credit:
            # Ohne Einwilligung zur Namensnennung kein Name, auch nicht nachträglich
            # (services.update_details): statt des Feldes nur „anonym“ (Ticket #33).
            return ["credit_display" if f == "credit_name" else f for f in self.fields]
        return self.fields

    def get_readonly_fields(self, request, obj=None):
        readonly = [
            "reference",
            "credit_display",
            "equipment_photo_display",
            "created_at",
            "merged_display",
            "deleted_at",
            "deleted_by",
            "amended_at",
        ]
        if obj is not None and (
            obj.is_deleted or obj.is_merged or not window.allowed(window.Action.OPERATOR_CORRECT)
        ):
            readonly += ["credit_name", "setup_description"]
        return readonly

    @admin.display(description="zusammengeführt in")
    def merged_display(self, submission):
        if not submission.is_merged:
            return "–"
        return format_html(
            '<a href="{}">{}</a> (am {})',
            _change_url(submission.merged_into_id),
            submission.merged_into,
            submission.merged_at.strftime("%d.%m.%Y %H:%M"),
        )

    @admin.display(description="Namensnennung", ordering="credit_name")
    def credit_display(self, submission):
        return submission.credit_name or "anonym"

    @admin.display(description="Equipment-Foto")
    def equipment_photo_display(self, submission):
        photo = submission.photo
        if photo is None:
            return "–"
        return format_html(
            '<a href="{}"><img src="{}" alt="Equipment-Foto (Vorschau)" style="max-width: 240px">'
            "</a><br>gespeichert am {} · "
            '<a href="{}">Foto in voller Größe</a> · <a href="{}">Foto löschen …</a>',
            _photo_url("photo", submission),
            _photo_url("photo_thumbnail", submission),
            photo.saved_at.strftime("%d.%m.%Y"),
            _photo_url("photo", submission),
            _photo_url("photo_delete", submission),
        )

    @admin.display(description="Setup")
    def setup_short(self, submission):
        return truncatechars(submission.setup_description, 40)

    @admin.display(description="Master", ordering="n_accepted")
    def master_count(self, submission):
        return submission.n_accepted

    @admin.display(description="Kanäle")
    def channels(self, submission):
        labels = {m.get_channel_display() for m in submission.accepted_masters}
        return ", ".join(sorted(labels)) or "–"

    @admin.display(description="Belegung", ordering="used")
    def used_display(self, submission):
        return filesizeformat(submission.used)

    @admin.display(description="Dubletten", boolean=True)
    def has_duplicates(self, submission):
        return submission.n_duplicates > 0

    @admin.display(description="gelöscht", boolean=True, ordering="deleted_at")
    def is_deleted(self, submission):
        return submission.is_deleted

    # -- Eingriffe im Auftrag der Teilnehmenden ---------------------------------

    def get_urls(self):
        view = self.admin_site.admin_view
        return [
            path(
                "<int:pk>/loeschen/",
                view(self.delete_submission_view),
                name="submissions_submission_delete_submission",
            ),
            path(
                "<int:pk>/master/<uuid:master_id>/loeschen/",
                view(self.delete_master_view),
                name="submissions_submission_master_delete",
            ),
            path(
                "<int:pk>/master/<uuid:master_id>/download/",
                view(self.download_view),
                name="submissions_submission_master_download",
            ),
            path(
                "<int:pk>/zusammenfuehren/",
                view(self.merge_view),
                name="submissions_submission_merge",
            ),
            path(
                "<int:pk>/foto/",
                view(self.photo_view),
                name="submissions_submission_photo",
            ),
            path(
                "<int:pk>/foto/vorschau/",
                view(self.photo_thumbnail_view),
                name="submissions_submission_photo_thumbnail",
            ),
            path(
                "<int:pk>/foto/loeschen/",
                view(self.delete_photo_view),
                name="submissions_submission_photo_delete",
            ),
            path(
                "<int:pk>/einwilligung/<int:consent_id>/widerrufen/",
                view(self.revoke_view),
                name="submissions_submission_consent_revoke",
            ),
            *super().get_urls(),
        ]

    def _confirm(self, request, submission, *, title, question, details=(), button):
        return TemplateResponse(
            request,
            "admin/submissions/confirm.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.opts,
                "original": submission,
                "title": title,
                "question": question,
                "details": details,
                "button": button,
                "cancel_url": _change_url(submission.pk),
            },
        )

    @staticmethod
    def _actor(request):
        return services.Operator(request.user)

    def _submission(self, request, pk):
        if not self.has_change_permission(request):
            raise Http404
        return get_object_or_404(Submission, pk=pk)

    @method_decorator(require_http_methods(["GET", "POST"]))
    def delete_submission_view(self, request, pk):
        submission = self._submission(request, pk)
        if submission.is_merged:
            raise Http404  # ein Alias hat nichts zu löschen; gelöscht wird das Ziel
        if request.method == "POST":
            if not submission.is_deleted:
                services.delete_submission(submission, actor=self._actor(request))
                self.message_user(request, f"Submission {submission} wurde gelöscht.")
            return HttpResponseRedirect(_change_url(submission.pk))
        return self._confirm(
            request,
            submission,
            title=f"Submission {submission} löschen",
            question=services.DELETE_SUBMISSION_QUESTION,
            details=[str(m) for m in submission.masters.filter(state__in=services.DELETABLE)],
            button="Ja, löschen",
        )

    @method_decorator(require_http_methods(["GET", "POST"]))
    def merge_view(self, request, pk):
        """Eine Quelle in diese Submission zusammenführen: erst Vorschau, dann Bestätigung."""
        target = self._submission(request, pk)
        if target.is_deleted or target.is_merged:
            raise Http404
        data = request.POST if request.method == "POST" else request.GET
        reference = data.get("quelle", "").strip().upper()
        source = Submission.objects.filter(reference=reference).first() if reference else None
        preview = services.merge_preview(target, source) if source else None
        if request.method == "POST" and preview is not None and preview.possible:
            try:
                services.merge_submissions(
                    target,
                    source,
                    actor=self._actor(request),
                    setup_description=request.POST.get("setup_description"),
                )
            except (services.MergeRefused, window.NotAllowed) as refused:
                reasons = getattr(refused, "reasons", None) or [str(refused)]
                preview = dataclasses.replace(preview, reasons=reasons)
            else:
                self.message_user(
                    request, f"Submission {source} wurde in {target} zusammengeführt."
                )
                return HttpResponseRedirect(_change_url(target.pk))
        return TemplateResponse(
            request,
            "admin/submissions/merge.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.opts,
                "original": target,
                "title": f"In Submission {target} zusammenführen",
                "reference": reference,
                "unknown": bool(reference) and source is None,
                "preview": preview,
                "cancel_url": _change_url(target.pk),
            },
        )

    def _master(self, request, pk, master_id):
        submission = self._submission(request, pk)
        return get_object_or_404(Master, submission=submission, public_id=master_id)

    @method_decorator(require_http_methods(["GET", "POST"]))
    def delete_master_view(self, request, pk, master_id):
        master = self._master(request, pk, master_id)
        if master.state not in services.DELETABLE or not window.allowed(
            window.Action.OPERATOR_CORRECT
        ):
            raise Http404
        submission = master.submission
        if request.method == "POST":
            description = services.master_label(master)
            services.delete_master(master, actor=self._actor(request))
            self.message_user(request, f"Master {description} wurde gelöscht.")
            return HttpResponseRedirect(_change_url(submission.pk))
        return self._confirm(
            request,
            submission,
            title=f"Master aus {submission} löschen",
            question=services.delete_master_question(master),
            details=[
                " · ".join(
                    [
                        master.get_channel_display(),
                        master.original_name,
                        _master_size(master),
                        master.get_state_display(),
                    ]
                )
            ],
            button="Ja, löschen",
        )

    def download_view(self, request, pk, master_id):
        master = self._master(request, pk, master_id)
        if master.state != Master.State.ACCEPTED:
            raise Http404
        url = get_storage().download_url(master.key)
        self.log_change(
            request,
            master.submission,
            f"Master {services.master_label(master)} heruntergeladen",
        )
        return HttpResponseRedirect(url)

    def _serve_photo(self, request, pk, *, thumbnail):
        return delivery.photo_response(self._submission(request, pk), thumbnail=thumbnail)

    def photo_view(self, request, pk):
        return self._serve_photo(request, pk, thumbnail=False)

    def photo_thumbnail_view(self, request, pk):
        return self._serve_photo(request, pk, thumbnail=True)

    @method_decorator(require_http_methods(["GET", "POST"]))
    def delete_photo_view(self, request, pk):
        submission = self._submission(request, pk)
        if submission.photo is None:
            raise Http404
        if request.method == "POST":
            services.delete_photo(submission, actor=self._actor(request))
            self.message_user(request, "Das Equipment-Foto und das Thumbnail wurden gelöscht.")
            return HttpResponseRedirect(_change_url(submission.pk))
        return self._confirm(
            request,
            submission,
            title=f"Equipment-Foto aus {submission} löschen",
            question=(
                "Foto und Thumbnail werden sofort und endgültig gelöscht. Das widerruft die "
                "Einwilligung zum Foto; sie bleibt mit dem Zeitpunkt des Widerrufs stehen."
            ),
            button="Ja, löschen",
        )

    @method_decorator(require_http_methods(["GET", "POST"]))
    def revoke_view(self, request, pk, consent_id):
        submission = self._submission(request, pk)
        # Nur Namensnennung und Equipment-Foto lassen sich widerrufen; für die Nutzung im Projekt
        # gibt es die Löschung der Submission.
        consent = get_object_or_404(
            Consent, pk=consent_id, submission=submission, kind__in=services.REVOCABLE
        )
        if request.method == "POST":
            if services.revoke(consent, actor=self._actor(request)):
                name = consent.get_kind_display()
                self.message_user(request, f"Widerruf ({name}) vermerkt.", messages.SUCCESS)
            return HttpResponseRedirect(_change_url(submission.pk))
        if consent.kind == Consent.Kind.EQUIPMENT_PHOTO:
            question = (
                "Widerruf der Einwilligung zum Equipment-Foto vermerken? Foto und Thumbnail "
                "werden sofort gelöscht. Die Einwilligung bleibt mit dem Zeitpunkt des Widerrufs "
                "stehen."
            )
        else:
            question = (
                "Widerruf der Einwilligung zur Namensnennung vermerken? Die Namensnennung wird "
                "gelöscht und aus den Begleitdateien entfernt; die Submission bleibt anonym. Die "
                "Einwilligung bleibt mit dem Zeitpunkt des Widerrufs stehen."
            )
        return self._confirm(
            request,
            submission,
            title=f"Widerruf für {submission}",
            question=question,
            button="Ja, Widerruf vermerken",
        )


# -- Master (Liste, z. B. abgelehnte nach Kategorie) ---------------------------


class ExposureForm(forms.ModelForm):
    """Belichtungsangaben im Admin: dieselben Regeln wie auf der Submission-Seite (ADR 0010).

    Zahlen sind Textfelder, damit `exposure.parse` wie auf der Submission-Seite auch ein
    Dezimalkomma annimmt.
    """

    exposure_per_light = forms.CharField(label="Belichtung pro Light (s)", required=False)
    light_count = forms.CharField(label="Anzahl Lights", required=False)
    total_exposure = forms.CharField(label="Gesamtbelichtung (s)", required=False)

    class Meta:
        model = Master
        fields = list(exposure.FIELDS)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in exposure.NUMBERS:
            self.initial[name] = exposure.show(getattr(self.instance, name))

    def clean(self):
        cleaned = super().clean()
        for name in exposure.FIELDS:
            if name in cleaned and name not in self.errors:
                try:
                    cleaned[name] = exposure.parse(name, cleaned[name])
                except exposure.InvalidInput as exc:
                    self.add_error(name, str(exc))
        return cleaned


@admin.register(Master, site=site)
class MasterAdmin(admin.ModelAdmin):
    list_display = [
        "submission_link",
        "channel",
        "original_name",
        "size",
        "state",
        "rejection_category",
        "rejection_reason",
        "created_at",
    ]
    list_filter = ["state", "rejection_category", "channel"]
    search_fields = ["submission__reference", "original_name", "sha256"]
    list_select_related = ["submission"]
    list_display_links = None
    # Ändern lassen sich nur die Belichtungsangaben angenommener Master, auch nach der Aktion.
    form = ExposureForm
    fields = [
        "submission_link",
        "channel",
        "original_name",
        *exposure.FIELDS,
        "sources",
        "creator",
        "header_channel",
        "header_exptime",
        "header_conflicts",
    ]
    readonly_fields = [
        "submission_link",
        "channel",
        "original_name",
        "sources",
        "creator",
        "header_channel",
        "header_exptime",
        "header_conflicts",
    ]

    def has_add_permission(self, request):
        return False

    def has_view_permission(self, request, obj=None):
        return super().has_view_permission(request, obj) and (
            obj is None or services.exposure_visible_to_operator(obj)
        )

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None
            or (
                services.exposure_visible_to_operator(obj)
                and window.allowed(window.Action.OPERATOR_CORRECT)
            )
        )

    def save_model(self, request, obj, form, change):
        # Geänderte Werte werden `manuell`; gespeichert wird über das Fachverhalten.
        changed = {name: form.cleaned_data[name] for name in form.changed_data}
        services.change_exposure(
            Master.objects.get(pk=obj.pk), changed, actor=services.Operator(request.user)
        )

    def log_change(self, request, obj, message):
        """Das Protokoll schreibt `services.change_exposure` selbst, an der Submission."""

    @admin.display(description="Herkunft")
    def sources(self, master):
        return format_html_join(
            ", ",
            "{}: {}",
            (
                (label, getattr(master, f"get_{name}_source_display")() or "–")
                for name, label in {"channel": "Kanal", **exposure.LABELS}.items()
            ),
        )

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Submission", ordering="submission__reference")
    def submission_link(self, master):
        url = _change_url(master.submission_id)
        return format_html('<a href="{}">{}</a>', url, master.submission.reference)


# -- Protokoll -----------------------------------------------------------------


@admin.register(ProtocolEntry, site=site)
class ProtocolAdmin(admin.ModelAdmin):
    """Wer hat wann was geändert, gelöscht, widerrufen oder heruntergeladen."""

    list_display = ["action_time", "user", "object_repr", "action_flag", "message"]
    list_filter = ["user", "action_flag"]
    search_fields = ["object_repr", "change_message"]
    date_hierarchy = "action_time"
    list_display_links = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Änderung")
    def message(self, entry):
        return entry.get_change_message()
