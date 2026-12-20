from datetime import timedelta
import hashlib
import uuid

from allauth.socialaccount.models import SocialAccount
from django.test import TestCase, override_settings
from django.urls import get_resolver
from django.utils.timezone import now

from apps.ai_push.models import AiPushJob
from apps.assets.models import Asset
from apps.billing.models import PlayOrder, Subscription, WatchFaceEntitlement
from apps.catalog.models import Listing, Publisher, Submission
from apps.compiler.models import Build
from apps.finance.models import (
    Allocation,
    Batch,
    PlayLedgerEntry,
    PlaySplit,
    Posting,
    Settlement,
    SourceLine,
)
from apps.projects.models import Member, Project
from apps.releases.models import Release
from apps.studio.models import Inspection, Link, Revision, Snapshot, Task, Variant

from . import dashboard_urls
from .models import Admission, ApiKey, Audit, InviteCode, User
from .views import digest


def _sign_in(client, user, provider="google", uid=None):
    uid = uid or f"uid-{user.pk}-{uuid.uuid4().hex[:8]}"
    Admission.objects.get_or_create(
        provider=provider,
        uid=uid,
        defaults={"display_name": user.first_name or "User", "enabled": True, "bound_user": user},
    )
    account = SocialAccount.objects.create(user=user, provider=provider, uid=uid)
    client.force_login(user)
    session = client.session
    session["identity"] = account.pk
    session.save()
    return account


@override_settings(
    SECURE_SSL_REDIRECT=False,
    IMAGE_DAILY_LIMIT=25,
    AI_PUSH_DAILY_LIMIT=15,
    OAUTH={"google": {"id": "gid", "secret": "gsec"}, "github": {"id": "", "secret": ""}, "apple": {"id": "", "secret": ""}},
)
class DashboardApiTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner-1", first_name="Owner One")
        self.collab = User.objects.create_user(username="collab-1", first_name="Collab One")
        self.staff = User.objects.create_user(username="staff-1", first_name="Staff One", is_staff=True)
        self.outsider = User.objects.create_user(username="out-1", first_name="Outsider")

        self.project = Project.objects.create(name="Horizon", slug="horizon")
        self.m_owner = Member.objects.create(project=self.project, user=self.owner, role="owner")
        self.m_collab = Member.objects.create(project=self.project, user=self.collab, role="creator")

        self.variant = Variant.objects.create(project=self.project, platform="wearos", seq=1)
        self.revision = Revision.objects.create(
            variant=self.variant,
            author=self.owner,
            seq=1,
            cff={"layers": []},
            digest="a" * 64,
            note="Initial dial layout",
            main=True,
        )
        self.asset = Asset.objects.create(
            project=self.project,
            author=self.owner,
            kind="wearos",
            size=4096,
            state="ready",
            digest="b" * 64,
        )
        self.release = Release.objects.create(
            project=self.project,
            author=self.owner,
            revision=self.revision,
            platform="wearos",
            artifact=self.asset,
            name="Horizon",
            version="1.0.0",
        )

    def test_unauthenticated_guards_and_zero_webhooks(self):
        get_paths = (
            "/api/v1/dashboard/overview",
            "/api/v1/dashboard/settings",
            "/api/v1/dashboard/activity",
            "/api/v1/dashboard/api-keys",
            "/api/v1/dashboard/members",
            "/api/v1/dashboard/invites",
            "/api/v1/dashboard/usage",
            "/api/v1/dashboard/billing",
        )
        for path in get_paths:
            resp = self.client.get(path)
            self.assertIn(resp.status_code, (401, 403), path)
            self.assertEqual(resp["Content-Type"], "application/json")

        post_paths = (
            ("/api/v1/dashboard/settings", {"display_name": "Nope"}),
            ("/api/v1/dashboard/api-keys", {"name": "Nope"}),
            (f"/api/v1/dashboard/api-keys/{uuid.uuid4()}/revoke", {}),
            (f"/api/v1/dashboard/members/{self.m_collab.pk}/role", {"role": "owner"}),
            (f"/api/v1/dashboard/members/{self.m_collab.pk}/remove", {}),
            ("/api/v1/dashboard/invites", {"max_uses": 1}),
            ("/api/v1/dashboard/invites/1/revoke", {}),
        )
        for path, body in post_paths:
            resp = self.client.post(path, body, content_type="application/json")
            self.assertIn(resp.status_code, (401, 403), path)

        for pattern in dashboard_urls.urlpatterns:
            self.assertNotIn("webhook", str(pattern.pattern).lower())
        _sign_in(self.client, self.owner)
        self.assertEqual(self.client.get("/api/v1/dashboard/webhooks").status_code, 404)
        self.assertIsNotNone(get_resolver().resolve("/api/v1/dashboard/overview"))

    def test_favicon_routes_return_svg(self):
        for path in ("/favicon.svg", "/favicon.ico", "/static/favicon.svg"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertEqual(resp["Content-Type"], "image/svg+xml", path)
            body = resp.content.decode("utf-8")
            self.assertIn("<svg", body)
            self.assertIn("</svg>", body)

    def test_overview_and_settings(self):
        _sign_in(self.client, self.owner)
        overview = self.client.get("/api/v1/dashboard/overview")
        self.assertEqual(overview.status_code, 200, overview.content)
        data = overview.json()
        self.assertEqual(data["plan_name"], "Pilot")
        self.assertEqual(data["user"]["id"], str(self.owner.public_id))
        self.assertEqual(data["counts"]["projects"], 1)
        self.assertEqual(data["counts"]["owned_projects"], 1)
        self.assertEqual(data["counts"]["releases"], 1)
        self.assertEqual(data["counts"]["asset_count"], 1)
        self.assertEqual(data["counts"]["storage_bytes"], 4096)
        self.assertEqual(data["counts"]["members_count"], 2)

        settings_get = self.client.get("/api/v1/dashboard/settings").json()
        self.assertEqual(settings_get["public_id"], str(self.owner.public_id))
        self.assertEqual(settings_get["display_name"], "Owner One")
        self.assertEqual(settings_get["providers"], ["google"])
        self.assertEqual(settings_get["identities"], ["google"])
        self.assertEqual(len(settings_get["projects"]), 1)

        bad = self.client.post(
            "/api/v1/dashboard/settings",
            {"display_name": "   "},
            content_type="application/json",
        )
        self.assertEqual(bad.status_code, 400)
        too_long = self.client.post(
            "/api/v1/dashboard/settings",
            {"display_name": "X" * 65},
            content_type="application/json",
        )
        self.assertEqual(too_long.status_code, 400)

        upd = self.client.post(
            "/api/v1/dashboard/settings",
            {"display_name": "  Lead Creator  "},
            content_type="application/json",
        )
        self.assertEqual(upd.status_code, 200, upd.content)
        self.assertEqual(upd.json()["display_name"], "Lead Creator")
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.first_name, "Lead Creator")
        self.assertTrue(Audit.objects.filter(actor=self.owner, action="dashboard.settings.update").exists())

    def test_api_keys_hash_only_one_time_reveal_and_user_scoped_revoke(self):
        _sign_in(self.client, self.owner)
        create = self.client.post(
            "/api/v1/dashboard/api-keys",
            {"name": "CI Key", "scopes": ["read", "build"], "days": 30},
            content_type="application/json",
        )
        self.assertEqual(create.status_code, 201, create.content)
        created = create.json()
        raw_secret = created["secret"]
        self.assertTrue(raw_secret.startswith("cw_live_"))
        self.assertNotIn("key_hash", created)
        self.assertEqual(created["scopes"], ["read", "build"])
        self.assertTrue(created["active"])

        obj = ApiKey.objects.get(public_id=created["id"])
        self.assertEqual(obj.key_hash, hashlib.sha256(raw_secret.encode()).hexdigest())
        self.assertNotIn(raw_secret, obj.key_prefix)

        audit_row = Audit.objects.get(actor=self.owner, action="dashboard.api_key.create")
        self.assertNotIn(raw_secret, audit_row.target)
        self.assertIn(obj.key_prefix, audit_row.target)

        listed = self.client.get("/api/v1/dashboard/api-keys").json()["items"]
        self.assertEqual(len(listed), 1)
        self.assertNotIn("secret", listed[0])
        self.assertNotIn("key_hash", listed[0])

        # Another user cannot revoke owner's API key
        self.client.logout()
        _sign_in(self.client, self.collab)
        forbidden = self.client.post(
            f"/api/v1/dashboard/api-keys/{obj.public_id}/revoke",
            {},
            content_type="application/json",
        )
        self.assertEqual(forbidden.status_code, 404)

        # Owner can revoke
        self.client.logout()
        _sign_in(self.client, self.owner)
        revoked = self.client.post(
            f"/api/v1/dashboard/api-keys/{obj.public_id}/revoke",
            {},
            content_type="application/json",
        )
        self.assertEqual(revoked.status_code, 200, revoked.content)
        self.assertTrue(revoked.json()["revoked"])
        self.assertFalse(revoked.json()["active"])
        self.assertTrue(Audit.objects.filter(actor=self.owner, action="dashboard.api_key.revoke").exists())

        # Invalid scope rejected
        bad_scope = self.client.post(
            "/api/v1/dashboard/api-keys",
            {"name": "Bad", "scopes": "admin"},
            content_type="application/json",
        )
        self.assertEqual(bad_scope.status_code, 400)

    def test_members_owner_guards_and_last_owner_protection(self):
        # Collaborator can read members but cannot mutate
        _sign_in(self.client, self.collab)
        listed = self.client.get("/api/v1/dashboard/members").json()
        self.assertEqual(len(listed["projects"]), 1)
        self.assertEqual(listed["projects"][0]["my_role"], "creator")
        self.assertFalse(listed["projects"][0]["can_manage"])
        self.assertEqual(
            self.client.post(
                f"/api/v1/dashboard/members/{self.m_collab.pk}/role",
                {"role": "owner"},
                content_type="application/json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/dashboard/members/{self.m_owner.pk}/remove",
                {},
                content_type="application/json",
            ).status_code,
            403,
        )

        # Owner cannot demote or remove the last owner
        self.client.logout()
        _sign_in(self.client, self.owner)
        self.assertEqual(
            self.client.post(
                f"/api/v1/dashboard/members/{self.m_owner.pk}/role",
                {"role": "creator"},
                content_type="application/json",
            ).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/dashboard/members/{self.m_owner.pk}/remove",
                {},
                content_type="application/json",
            ).status_code,
            409,
        )

        # Promote collaborator -> owner, then demote original owner succeeds, then remove collaborator
        promo = self.client.post(
            f"/api/v1/dashboard/members/{self.m_collab.pk}/role",
            {"role": "owner"},
            content_type="application/json",
        )
        self.assertEqual(promo.status_code, 200, promo.content)
        self.assertEqual(promo.json()["role"], "owner")
        self.assertEqual(promo.json()["owner_count"], 2)

        rem = self.client.post(
            f"/api/v1/dashboard/members/{self.m_collab.pk}/remove",
            {},
            content_type="application/json",
        )
        self.assertEqual(rem.status_code, 200, rem.content)
        self.assertEqual(rem.json()["owner_count"], 1)
        self.assertFalse(Member.objects.filter(pk=self.m_collab.pk).exists())

    def test_invites_permissions_creation_and_revocation(self):
        # Collaborator cannot manage registration invites
        _sign_in(self.client, self.collab)
        get_c = self.client.get("/api/v1/dashboard/invites").json()
        self.assertFalse(get_c["can_manage_registration_invites"])
        self.assertEqual(get_c["registration_invites"], [])
        self.assertEqual(
            self.client.post(
                "/api/v1/dashboard/invites",
                {"max_uses": 1},
                content_type="application/json",
            ).status_code,
            403,
        )

        # Staff creates an owner-role invite
        self.client.logout()
        _sign_in(self.client, self.staff)
        staff_inv = self.client.post(
            "/api/v1/dashboard/invites",
            {"code": "STAF-1234-ABCD", "max_uses": 2, "days": 14, "initial_role": "owner", "note": "staff batch"},
            content_type="application/json",
        )
        self.assertEqual(staff_inv.status_code, 201, staff_inv.content)
        self.assertEqual(staff_inv.json()["code"], "STAF-1234-ABCD")
        self.assertNotIn("code_digest", staff_inv.json())
        staff_inv_id = staff_inv.json()["id"]

        # Non-staff owner cannot create owner-role invite or revoke staff invite
        self.client.logout()
        _sign_in(self.client, self.owner)
        self.assertEqual(
            self.client.post(
                "/api/v1/dashboard/invites",
                {"initial_role": "owner"},
                content_type="application/json",
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                f"/api/v1/dashboard/invites/{staff_inv_id}/revoke",
                {},
                content_type="application/json",
            ).status_code,
            403,
        )

        # Add a project invite link so GET invites includes project_invites
        Link.objects.create(
            project=self.project,
            author=self.owner,
            recipient=self.outsider,
            token_hash="c" * 64,
            expires=now() + timedelta(days=3),
        )

        owner_inv = self.client.post(
            "/api/v1/dashboard/invites",
            {"max_uses": 3, "days": 7, "initial_role": "creator", "note": "design team"},
            content_type="application/json",
        )
        self.assertEqual(owner_inv.status_code, 201, owner_inv.content)
        raw_code = owner_inv.json()["code"]
        inv_id = owner_inv.json()["id"]
        db_inv = InviteCode.objects.get(pk=inv_id)
        self.assertEqual(db_inv.code_digest, digest(raw_code))
        audit_row = Audit.objects.get(actor=self.owner, action="dashboard.invite.create")
        self.assertNotIn(raw_code, audit_row.target)

        listed = self.client.get("/api/v1/dashboard/invites").json()
        self.assertTrue(listed["can_manage_registration_invites"])
        self.assertEqual(len(listed["registration_invites"]), 1)
        self.assertNotIn("code_digest", listed["registration_invites"][0])
        self.assertNotIn("code", listed["registration_invites"][0])
        self.assertEqual(len(listed["project_invites"]), 1)
        self.assertEqual(listed["project_invites"][0]["recipient_name"], "Outsider")

        revoked = self.client.post(
            f"/api/v1/dashboard/invites/{inv_id}/revoke",
            {},
            content_type="application/json",
        )
        self.assertEqual(revoked.status_code, 200, revoked.content)
        self.assertFalse(revoked.json()["enabled"])
        self.assertEqual(revoked.json()["status"], "revoked")

    def test_activity_and_usage_real_data(self):
        ai_task = Task.objects.create(
            project=self.project, author=self.owner, kind="ai_push", state="done", payload={}
        )
        AiPushJob.objects.create(
            author=self.owner,
            task=ai_task,
            prompt="Minimal midnight dial",
            status="push_ready",
        )
        compile_task = Task.objects.create(
            project=self.project, author=self.owner, kind="compile", state="done", payload={}
        )
        Build.objects.create(
            project=self.project,
            author=self.owner,
            variant=self.variant,
            revision=self.revision,
            task=compile_task,
            target_format="wearos_wff_apk",
            package_name="com.coowatch.horizon",
        )
        Task.objects.create(
            project=self.project, author=self.owner, kind="preview", state="done", payload={}
        )
        Task.objects.create(
            project=self.project, author=self.owner, kind="upscale", state="queued", payload={}
        )
        ApiKey.objects.create(
            user=self.owner, name="Active", key_prefix="cw_live_aaaa…", key_hash="d" * 64
        )
        Audit.objects.create(
            actor=self.owner, action="test.event", target="ok", request_id=uuid.uuid4()
        )

        _sign_in(self.client, self.owner)
        all_act = self.client.get("/api/v1/dashboard/activity?limit=10").json()
        kinds = {item["kind"] for item in all_act["items"]}
        self.assertEqual(kinds, {"ai", "compile", "studio", "audit"})

        ai_only = self.client.get("/api/v1/dashboard/activity?kind=ai").json()
        self.assertTrue(ai_only["items"])
        self.assertTrue(all(item["kind"] == "ai" for item in ai_only["items"]))

        usage = self.client.get("/api/v1/dashboard/usage").json()
        self.assertEqual(usage["storage"], {"bytes": 4096, "asset_count": 1})
        self.assertEqual(usage["releases"]["count"], 1)
        self.assertEqual(usage["jobs"]["ai_push_total"], 1)
        self.assertEqual(usage["jobs"]["ai_push_today"], 1)
        self.assertEqual(usage["jobs"]["ai_push_daily_limit"], 15)
        self.assertEqual(usage["jobs"]["image_jobs_total"], 2)
        self.assertEqual(usage["jobs"]["image_jobs_today"], 2)
        self.assertEqual(usage["jobs"]["image_daily_limit"], 25)
        self.assertEqual(usage["jobs"]["builds_total"], 1)
        self.assertEqual(usage["jobs"]["builds_today"], 1)
        self.assertEqual(usage["api_keys"], {"total": 1, "active": 1})

    def test_billing_reads_real_subscriptions_entitlements_orders_and_payouts(self):
        ts = now()
        sub = Subscription.objects.create(
            user=self.owner,
            product_id="coowatch_pro_monthly",
            plan_interval="monthly",
            purchase_token_hash="e" * 64,
            latest_order_id="GPA.100",
            state="active",
            started_at=ts - timedelta(days=5),
            expires_at=ts + timedelta(days=25),
            auto_renewing=True,
        )
        listing = Listing.objects.create(variant=self.variant, region="GLOBAL")
        order = PlayOrder.objects.create(
            user=self.owner,
            order_id="GPA.100",
            purchase_token_hash="e" * 64,
            purchase_type="subscription",
            product_id="coowatch_pro_monthly",
            package_name="com.coowatch.push",
            subscription=sub,
            gross_minor=499,
            store_fee_minor=75,
            net_minor=424,
            currency="USD",
            state="confirmed",
            purchased_at=ts,
        )
        WatchFaceEntitlement.objects.create(
            user=self.owner,
            listing=listing,
            order=order,
            product_id="coowatch_face_1",
            source="purchase",
            active=True,
        )

        # Real finance batch + allocation + settlement + PlaySplit
        check_task = Task.objects.create(
            project=self.project, author=self.owner, kind="check", state="done", payload={}
        )
        insp = Inspection.objects.create(task=check_task, release=self.release, revision=self.revision)
        snap = Snapshot.objects.create(
            inspection=insp, author=self.owner, document=b"{}", digest="f" * 64, state="signed"
        )
        pub = Publisher.objects.create(
            project=self.project, user=self.owner, platform="huawei", name="PubA", proof="ok"
        )
        submission = Submission.objects.create(
            listing=listing,
            snapshot=snap,
            publisher=pub,
            generation=1,
            external_id="ext-1",
            evidence="ok",
            state="live",
        )
        batch = Batch.objects.create(
            author=self.owner,
            publisher="PubA",
            period="2026-12",
            currency="CNY",
            simulation=False,
            file_hash="1" * 64,
            digest="2" * 64,
        )
        line = SourceLine.objects.create(
            batch=batch, number=1, source="src-1", external_id="ext-1", region="GLOBAL", net_minor=1000
        )
        posting = Posting.objects.create(
            line=line, source_key="3" * 64, submission=submission, reference="src-1"
        )
        alloc = Allocation.objects.create(
            posting=posting, party=str(self.owner.public_id), amount=850
        )
        Settlement.objects.create(allocation=alloc, amount=850, state="pending")

        ple = PlayLedgerEntry.objects.create(
            order_id="GPA.100",
            entry_type="sale",
            purchase_type="subscription",
            submission=submission,
            period="2026-12",
            currency="USD",
            gross_minor=499,
            store_fee_minor=75,
            net_minor=424,
            purchased_at=ts,
        )
        PlaySplit.objects.create(
            entry=ple,
            submission=submission,
            party=str(self.owner.public_id),
            split_key="owner",
            bps=10000,
            amount=360,
        )

        _sign_in(self.client, self.owner)
        resp = self.client.get("/api/v1/dashboard/billing")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        self.assertEqual(data["plan"]["name"], "Pro Monthly")
        self.assertEqual(data["plan"]["interval"], "monthly")
        self.assertEqual(len(data["subscriptions"]), 1)
        self.assertEqual(data["entitlements"]["active_count"], 1)
        self.assertEqual(data["orders"]["count"], 1)
        self.assertEqual(data["payouts"]["pending_settlements_minor"], 850)
        self.assertEqual(data["payouts"]["paid_settlements_minor"], 0)
        by_cur = {row["currency"]: row for row in data["payouts"]["currencies"]}
        self.assertEqual(by_cur["CNY"]["real_total_minor"], 850)
        self.assertEqual(by_cur["USD"]["play_total_minor"], 360)
