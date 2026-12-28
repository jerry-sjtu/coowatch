from django.conf import settings
from django.contrib.admin import AdminSite, ModelAdmin
from django.http import Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect
from django.urls import include, path
from django.views.decorators.http import require_GET
from django.views.generic import TemplateView

from apps.accounts import views as auth
from apps.accounts.models import Audit
from apps.assets import views as assets
from apps.catalog import public, publishing, timeline
from apps.catalog.models import Feedback
from apps.finance import operations as ops
from apps.finance import views as finance
from apps.finance.metrics import metrics
from apps.releases import views as releases


class PilotAdmin(AdminSite):
    def login(self, request, extra_context=None):
        if request.user.is_authenticated:
            return HttpResponseForbidden()
        return redirect("/")

    def logout(self, request, extra_context=None):
        return auth.signout(request)

    def get_urls(self):
        return [
            p
            for p in super().get_urls()
            if getattr(p, "name", None)
            not in ("password_change", "password_change_done")
        ]


class AuditLog(ModelAdmin):
    list_display = ("at", "actor", "action", "target", "request_id")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class FeedbackLog(AuditLog):
    list_display = ("created", "project", "device", "message")


admin = PilotAdmin()
admin.register(Feedback, FeedbackLog)
admin.register(Audit, AuditLog)
api = [
    path("metrics", metrics),
    path("operations", ops.operations),
    path("projects/<uuid:id>/disputes", ops.dispute),
    path("disputes/<uuid:id>/resolve", ops.resolve),
    path("projects/<uuid:id>/interviews", ops.interview),
    path("allocations/<uuid:id>/settle", ops.payment),
    path("allocations/<uuid:id>/proof", ops.proof),
    path("publishing", publishing.desk),
    path("submissions/<uuid:id>/channel", timeline.confirm),
    path("releases/<uuid:id>/submit", publishing.submit),
    path("submissions/<uuid:id>/verify", publishing.decide),
    path("listings/<uuid:id>/withdraw", publishing.withdraw),
    path("listings/<uuid:id>/metadata", publishing.metadata),
    path("works/<slug:slug>", public.work),
    path("works/<slug:slug>/cover.png", public.cover),
    path("works/<slug:slug>/qr.png", public.qr),
    path("works/<slug:slug>/observe", public.observe),
    path("works/<slug:slug>/feedback", public.feedback),
    path("deliveries/<uuid:id>/face.watchface", public.deliver),
    path("imports", finance.imports),
    path("imports/<uuid:id>", finance.detail),
    path("imports/<uuid:id>/review", finance.review),
    path("me/statements", finance.statements),
    path("", include("apps.studio.urls")),
    path("", include("apps.compiler.urls")),
    path("", include("apps.agent.urls")),
    path("mobile/", include("apps.accounts.mobile_urls")),
    path("mobile/", include("apps.catalog.mobile_urls")),
    path("mobile/", include("apps.billing.urls")),
    path("mobile/", include("apps.ai_push.urls")),
    path("dashboard/", include("apps.accounts.dashboard_urls")),
    path("me", auth.me),
    path("logout", auth.signout),
    path("projects/<uuid:id>", releases.workspace),
    path("assets/uploads", assets.uploads),
    path("assets/<uuid:id>/bytes", assets.local_put),
    path("assets/<uuid:id>/complete", assets.complete),
    path("assets/<uuid:id>", assets.status),
    path("assets/<uuid:id>/proxy", assets.download, {"proxy": True}),
    path("assets/<uuid:id>/file", assets.download),
    path("assets/<uuid:id>/face.watchface", assets.download),
    path("releases", releases.register),
    path("releases/<uuid:id>/tests/page", releases.older, {"kind": "tests"}),
    path("releases/<uuid:id>/trials/page", releases.older, {"kind": "trials"}),
    path("releases/<uuid:id>/tests/batch", releases.record_batch),
    path("releases/<uuid:id>/tests", releases.record),
    path("releases/<uuid:id>/trials", releases.record, {"trial": True}),
]
@require_GET
def favicon(request):
    icon_path = settings.DIST / "assets" / "favicon.svg"
    if not icon_path.is_file():
        raise Http404
    response = HttpResponse(icon_path.read_bytes(), content_type="image/svg+xml")
    response["Cache-Control"] = "public, max-age=86400"
    return response


urlpatterns = [
    path("favicon.svg", favicon),
    path("favicon.ico", favicon),
    path("static/favicon.svg", favicon),
    path("w/<slug:slug>", public.share),
    path("", TemplateView.as_view(template_name="index.html")),
    path("healthz", lambda request: JsonResponse({"ok": True})),
    path("auth/demo", auth.demo_login),
    path("auth/<str:p>/start", auth.start),
    path("auth/<str:p>/unbind", auth.unbind),
    path("auth/apple/callback", auth.apple_post),
    path(
        "auth/apple/finish", require_GET(auth.callback), {"p": "apple", "finish": True}
    ),
    path("auth/<str:p>/callback", auth.get_callback),
    path("admin/", admin.urls),
    path("api/v1/", include(api)),
]
