"""Domain tools exposed to Deep Agents for Coowatch AI-Native Watch Face Studio."""

import base64
import copy
import io
import json
import os
import tempfile
from pathlib import Path

import httpx
import jsonpatch
from langchain_core.tools import tool
from PIL import Image

from apps.assets.models import Asset
from apps.compiler.garmin_v3 import GarminCiqEmitterV3
from apps.compiler.wearos_v3 import WearOsWffEmitterV3
from apps.studio.cff_v3 import (
    iter_v3_nodes,
    map_v3_to_platform,
    upgrade_v2_to_v3,
    validate_v3_design,
)
from apps.studio.design import validate_design
from apps.studio.fonts import list_font_catalog
from apps.studio.models import Draft
from apps.studio.render import read_asset
from apps.studio.render_v3 import render_preview_matrix
from apps.studio.versions import revision as create_revision
from apps.studio.versions import set_draft

from .blueprints import (
    ensure_project_png_asset,
    ensure_project_svg_asset,
    extract_palette_from_image,
    generate_procedural_artwork,
)
from .presets import generate_mascot_spritesheet_png


class _DummyBuild:
    """Lightweight build stub for instant dry-run emitter validation inside agent loop."""

    def __init__(self, project, revision, target_devices=None):
        self.project = project
        self.revision = revision
        self.package_name = ""
        self.version_name = f"1.0.{getattr(revision, 'seq', 0)}"
        self.version_code = max(1, getattr(revision, "seq", 1))
        self.signing_mode = "debug"
        self.target_devices = target_devices or ["fenix847mm", "venu3", "fenix7", "fr55"]


class _DummyRevision:
    def __init__(self, variant, cff):
        self.variant = variant
        self.cff = cff
        self.seq = variant.seq + 1


def _try_external_image_gateway(prompt: str, count: int) -> list[bytes]:
    """Optional hook to call a configured external image generation gateway if env is set."""
    gateway = (os.environ.get("COOWATCH_IMAGE_GATEWAY_URL") or "").strip()
    if not gateway:
        return []
    api_key = (os.environ.get("COOWATCH_IMAGE_GATEWAY_KEY") or "").strip()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        resp = httpx.post(
            gateway,
            json={"prompt": prompt, "n": count, "transparent": True, "size": "512x512"},
            headers=headers,
            timeout=25.0,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        out = []
        for item in (data.get("images") or data.get("data") or [])[:count]:
            b64 = item.get("b64_json") or item.get("base64")
            if b64:
                out.append(base64.b64decode(b64))
        return out
    except Exception:  # noqa: BLE001
        return []


def _compact_png_data_url(png_bytes: bytes, size: int = 224) -> str:
    with Image.open(io.BytesIO(png_bytes)) as img:
        thumb = img.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        thumb.save(buf, "PNG", optimize=True)
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def build_agent_tools(project, variant, user, draft: Draft):
    """Create project-scoped Deep Agent tools bound to the authenticated user & draft."""

    def _current_cff() -> dict:
        draft.refresh_from_db()
        if draft.cff.get("schemaVersion") == 3:
            return copy.deepcopy(draft.cff)
        return upgrade_v2_to_v3(draft.cff)

    @tool
    def inspect_workspace_design() -> str:
        """Inspect the current CFF v3 watch face design, available project assets, and font catalog."""
        cff = _current_cff()
        assets = [
            {"id": str(a.public_id), "kind": a.kind, "size": a.size}
            for a in Asset.objects.filter(
                project=project, state="ready", kind__in=("artwork", "svg", "font")
            ).order_by("-pk")[:30]
        ]
        return json.dumps(
            {
                "platform": variant.platform,
                "target": cff.get("target"),
                "schemaVersion": cff.get("schemaVersion"),
                "nodeCount": sum(1 for _ in iter_v3_nodes(cff.get("nodes", []))),
                "cff": cff,
                "assets": assets,
                "fontCatalog": list_font_catalog(),
            },
            ensure_ascii=False,
        )

    @tool
    def create_svg_icon_asset(svg_xml: str, label: str = "custom_icon") -> str:
        """Validate, sanitize, and register an SVG vector icon asset in the project library."""
        asset = ensure_project_svg_asset(project, user, svg_xml, proof=f"AI-authored SVG ({label})")
        return json.dumps(
            {"asset_id": str(asset.public_id), "kind": "svg", "url": f"/api/v1/assets/{asset.public_id}/proxy"},
            ensure_ascii=False,
        )

    @tool
    def analyze_reference_image(asset_id: str) -> str:
        """Inspect a user-uploaded reference image asset to extract its color palette, tone, and dimensions."""
        asset = Asset.objects.filter(project=project, public_id=asset_id, state="ready").first()
        if not asset:
            return json.dumps({"ok": False, "error": f"Asset {asset_id} not found in project"})
        raw = read_asset(asset)
        palette = extract_palette_from_image(raw)
        with Image.open(io.BytesIO(raw)) as img:
            w, h = img.size
        return json.dumps(
            {
                "ok": True,
                "asset_id": str(asset.public_id),
                "width": w,
                "height": h,
                "aspect": round(w / max(1, h), 3),
                "palette": palette,
            },
            ensure_ascii=False,
        )

    @tool
    def generate_image_assets(
        prompt: str,
        style: str = "auto",
        count: int = 3,
        accent_hex: str = "#38BDF8",
    ) -> str:
        """Generate transparent-background artwork or sprite-sheet candidates for ANY watch face style."""
        n = max(1, min(4, int(count or 3)))
        lower = f"{prompt} {style}".lower()
        is_retro_sprite = style == "retro_sprite" or any(
            k in lower for k in ("sprite", "精灵", "小人", "pip", "辐射", "fallout", "走路")
        )
        candidates = []

        if is_retro_sprite:
            specs = [
                ("classic_walk", "经典步态精灵", "6 帧透明底循环行走精灵表"),
                ("thumbs_up", "竖拇指致敬精灵", "6 帧透明底挥手致敬循环"),
                ("helmet_scout", "护目镜侦察兵", "6 帧透明底科幻头盔侦察步态"),
            ][:n]
            for sid, title, desc in specs:
                png_bytes = generate_mascot_spritesheet_png(style=sid, frames=6)
                asset = ensure_project_png_asset(project, user, png_bytes, proof=f"AI sprite ({sid})")
                candidates.append(
                    {
                        "id": sid,
                        "title": title,
                        "description": desc,
                        "asset_id": str(asset.public_id),
                        "preview_url": f"/api/v1/assets/{asset.public_id}/proxy",
                        "isSprite": True,
                        "columns": 6,
                        "rows": 1,
                        "license": "AI Original · Commercial & Remix OK",
                    }
                )
        else:
            ext_imgs = _try_external_image_gateway(prompt, n)
            variant_labels = [
                ("motif_a", "方案 A · 核心视觉纹样", "高对比主视觉装饰，适配暗底表盘"),
                ("motif_b", "方案 B · 几何精密构图", "对称层次纹理，兼顾指针/数字可读性"),
                ("motif_c", "方案 C · 极简氛围点缀", "轻量留白视觉元素，降低 AOD 负担"),
                ("motif_d", "方案 D · 动态焦点构图", "强视觉焦点的表盘中心装饰"),
            ]
            for idx in range(n):
                vid, title, desc = variant_labels[idx]
                png_bytes = (
                    ext_imgs[idx]
                    if idx < len(ext_imgs)
                    else generate_procedural_artwork(prompt, variant_idx=idx, accent_hex=accent_hex)
                )
                asset = ensure_project_png_asset(
                    project, user, png_bytes, proof=f"AI artwork ({prompt[:60]} · {vid})"
                )
                candidates.append(
                    {
                        "id": vid,
                        "title": title,
                        "description": desc,
                        "asset_id": str(asset.public_id),
                        "preview_url": f"/api/v1/assets/{asset.public_id}/proxy",
                        "isSprite": False,
                        "columns": 1,
                        "rows": 1,
                        "license": "AI Original · Commercial & Remix OK",
                    }
                )
        return json.dumps(
            {"prompt": prompt, "style": style, "candidates": candidates},
            ensure_ascii=False,
        )

    @tool
    def apply_cff_v3_design(cff_json: str) -> str:
        """Validate a full CFF v3 JSON watch face scene graph and persist it to the live user draft."""
        parsed = json.loads(cff_json) if isinstance(cff_json, str) else cff_json
        validate_v3_design(variant, parsed)
        set_draft(draft, parsed, draft.base, draft.source)
        return json.dumps(
            {
                "ok": True,
                "etag": draft.etag,
                "nodeCount": sum(1 for _ in iter_v3_nodes(parsed.get("nodes", []))),
            }
        )

    @tool
    def patch_cff_v3(patch_json: str) -> str:
        """Apply an RFC 6902 JSON Patch array to the current CFF v3 draft, validate, and persist it."""
        ops = json.loads(patch_json) if isinstance(patch_json, str) else patch_json
        if not isinstance(ops, list):
            raise ValueError("patch_json must be a JSON array of RFC 6902 patch operations")
        current = _current_cff()
        patched = jsonpatch.apply_patch(current, ops, in_place=False)
        validate_v3_design(variant, patched)
        set_draft(draft, patched, draft.base, draft.source)
        return json.dumps(
            {
                "ok": True,
                "etag": draft.etag,
                "appliedOps": len(ops),
                "nodeCount": sum(1 for _ in iter_v3_nodes(patched.get("nodes", []))),
            }
        )

    @tool
    def render_visual_critique_matrix(palette_name: str = "", include_data_urls: bool = False) -> str:
        """Render Active, AOD, Stress (23:59 + 100%), and Garmin MIP 64-color views and report AOD & layout diagnostics."""
        cff = _current_cff()
        resolved_assets = validate_v3_design(variant, cff)
        assets_bytes = {k: read_asset(a) for k, a in resolved_assets.items()}
        matrix = render_preview_matrix(
            cff, assets_bytes, palette_name=palette_name or None
        )
        payload = {
            "aod_on_pixel_ratio": matrix["aod_on_pixel_ratio"],
            "aod_wearos_pass": matrix["aod_on_pixel_ratio"] <= 0.15,
            "aod_garmin_amoled_pass": matrix["aod_on_pixel_ratio"] <= 0.10,
            "blocks": matrix["blocks"],
            "warnings": matrix["warnings"],
            "active_bytes": len(matrix["active_png"]),
            "aod_bytes": len(matrix["aod_png"]),
            "mip64_bytes": len(matrix["mip64_png"]),
        }
        if include_data_urls:
            payload["active_preview_data_url"] = _compact_png_data_url(matrix["active_png"])
            payload["aod_preview_data_url"] = _compact_png_data_url(matrix["aod_png"])
        return json.dumps(payload)

    @tool
    def compile_cross_platform_preview(platforms: str = "wearos,garmin") -> str:
        """Compile the current CFF v3 draft with Wear OS WFF v3 and Garmin CIQ v3 emitters and return diagnostics."""
        cff = _current_cff()
        requested = [p.strip() for p in platforms.split(",") if p.strip() in ("wearos", "garmin")]
        if not requested:
            requested = ["wearos", "garmin"]
        reports = {}
        for plat in requested:
            target_cff, map_warnings = (
                (copy.deepcopy(cff), []) if plat == variant.platform else map_v3_to_platform(cff, plat)
            )
            dummy_var = type("V", (), {"platform": plat, "project": project, "seq": variant.seq})()
            resolved_assets = validate_design(dummy_var, target_cff)
            dummy_rev = _DummyRevision(dummy_var, target_cff)
            dummy_build = _DummyBuild(project, dummy_rev)
            with tempfile.TemporaryDirectory() as tmp:
                out_dir = Path(tmp) / plat
                out_dir.mkdir(parents=True, exist_ok=True)
                try:
                    if plat == "wearos":
                        diag = WearOsWffEmitterV3().emit(dummy_build, dummy_rev, resolved_assets, out_dir)
                        xml_exists = (out_dir / "res" / "raw" / "watchface.xml").is_file()
                        reports["wearos"] = {
                            "status": "ok",
                            "xml_valid": xml_exists,
                            "aod_on_pixel_ratio": diag.get("aod_on_pixel_ratio", 0.0),
                            "drawable_bytes": diag.get("drawable_bytes", 0),
                            "bundled_fonts": diag.get("bundled_fonts", []),
                            "palette_presets": diag.get("palette_presets", []),
                            "warnings": [*map_warnings, *diag.get("warnings", [])],
                        }
                    else:
                        diag = GarminCiqEmitterV3().emit(dummy_build, dummy_rev, resolved_assets, out_dir)
                        mc_exists = (out_dir / "source" / "CoowatchView.mc").is_file()
                        reports["garmin"] = {
                            "status": "ok",
                            "monkey_c_generated": mc_exists,
                            "aod_on_pixel_ratio": diag.get("aod_on_pixel_ratio", 0.0),
                            "devices": diag.get("devices", {}),
                            "warnings": [*map_warnings, *diag.get("warnings", [])],
                        }
                except Exception as exc:  # noqa: BLE001
                    reports[plat] = {"status": "error", "error": str(exc), "warnings": map_warnings}
        return json.dumps(reports, ensure_ascii=False)

    @tool
    def commit_mainline_version(note: str = "AI-Native Studio design update") -> str:
        """Commit the current CFF v3 draft as an official Mainline Revision on the project variant."""
        cff = _current_cff()
        rev = create_revision(
            variant,
            user,
            cff,
            variant.head,
            main=True,
            note=(note or "AI-Native Studio design update")[:300],
            minutes=0,
        )
        set_draft(draft, cff, rev, draft.source)
        return json.dumps(
            {"ok": True, "revision_id": str(rev.public_id), "seq": rev.seq, "digest": rev.digest}
        )

    return {
        "inspect_workspace_design": inspect_workspace_design,
        "create_svg_icon_asset": create_svg_icon_asset,
        "analyze_reference_image": analyze_reference_image,
        "generate_image_assets": generate_image_assets,
        "apply_cff_v3_design": apply_cff_v3_design,
        "patch_cff_v3": patch_cff_v3,
        "render_visual_critique_matrix": render_visual_critique_matrix,
        "compile_cross_platform_preview": compile_cross_platform_preview,
        "commit_mainline_version": commit_mainline_version,
    }
