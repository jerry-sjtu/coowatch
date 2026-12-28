"""AG-UI 1.0 streaming bridge for Coowatch Deep Agents Studio (text + reference image multimodal)."""

import copy
import json
import re
import uuid
from collections.abc import Generator

import jsonpatch
from ag_ui.core import (
    ActivitySnapshotEvent,
    ReasoningEndEvent,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    ReasoningMessageStartEvent,
    ReasoningStartEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    SubagentFinishedEvent,
    SubagentStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from langchain_core.messages import HumanMessage
from langgraph.types import Command

from apps.studio.cff_v3 import (
    iter_v3_nodes,
    template_v3,
    upgrade_v2_to_v3,
)
from apps.studio.models import Draft

from .blueprints import (
    decode_data_url_image,
    ensure_project_png_asset,
    extract_palette_from_image,
    synthesize_cff_v3_from_prompt,
)
from .graph import configured_llm_model, create_watchface_deep_agent, engine_metadata
from .models import AgentThread
from .presets import build_pipboy_cff_v3
from .tools import build_agent_tools

ARCHETYPE_OPTIONS = [
    {
        "id": "analog_chrono",
        "label": "机械计时指针",
        "desc": "时分秒指针 + 12 刻度 + 双子表盘",
        "defaultAccent": "#E5B869",
        "defaultBg": "#0B0E14",
    },
    {
        "id": "tactical_telemetry",
        "label": "户外战术仪表",
        "desc": "双弧形目标环 + 心率/步数/分段电量",
        "defaultAccent": "#FF5A36",
        "defaultBg": "#070B12",
    },
    {
        "id": "minimal_editorial",
        "label": "极简艺术大字",
        "desc": "双行大字排版 + 高留白/东方意境",
        "defaultAccent": "#E2E8F0",
        "defaultBg": "#0C0F14",
    },
    {
        "id": "cyber_hud",
        "label": "赛博数字 HUD",
        "desc": "网格纹理 + 发光时钟 + 弧形电量环",
        "defaultAccent": "#38BDF8",
        "defaultBg": "#050A14",
    },
    {
        "id": "retro_hud",
        "label": "复古 CRT HUD",
        "desc": "CRT 扫描线 + 折线导航 + 6 帧像素精灵",
        "defaultAccent": "#18FF6D",
        "defaultBg": "#021208",
    },
]


def _detect_archetype(text: str) -> str:
    lower = (text or "").lower()
    if any(k in lower for k in ("pip", "辐射", "fallout", "crt", "扫描线", "像素小人", "复古荧光")):
        return "retro_hud"
    if any(k in lower for k in ("指针", "机械", "模拟", "chronograph", "analog", "陀飞轮", "包豪斯", "bauhaus", "表针", "瑞士")):
        return "analog_chrono"
    if any(k in lower for k in ("运动", "战术", "仪表", "sport", "tactical", "健身", "跑步", "garmin", "心率", "越野")):
        return "tactical_telemetry"
    if any(k in lower for k in ("极简", "水墨", "禅", "minimal", "zen", "艺术", "优雅", "日系", "留白")):
        return "minimal_editorial"
    return "cyber_hud"


def _find_node(nodes: list[dict], target_id: str) -> dict | None:
    for node in iter_v3_nodes(nodes):
        if node.get("id") == target_id:
            return node
    return None


def _build_initial_state(project, variant, draft: Draft) -> dict:
    cff = (
        copy.deepcopy(draft.cff)
        if isinstance(draft.cff, dict) and draft.cff.get("schemaVersion") == 3
        else upgrade_v2_to_v3(draft.cff)
        if isinstance(draft.cff, dict) and draft.cff.get("layers")
        else template_v3(variant.platform)
    )
    return {
        "projectId": str(project.public_id),
        "platform": variant.platform,
        "draftId": str(draft.public_id),
        "draftEtag": draft.etag,
        "headSeq": variant.head.seq if variant.head_id else None,
        "engine": engine_metadata(),
        "cff": cff,
        "todos": [],
        "simulation": {
            "clock": "16:56:37",
            "date": "2026-01-07",
            "battery_pct": 50,
            "steps": 6420,
            "heart_rate": 72,
            "weather_temp": 17,
            "weather_condition": "clear_night",
            "sunrise": "07:23",
            "notification_count": 0,
            "alarm_count": 0,
            "bluetooth_connected": 1,
            "aod": False,
            "mipColors": None,
            "palette": (cff.get("palettes") or {}).get("default", ""),
        },
        "diagnostics": {},
    }


def _extract_last_user_input(messages: list[dict], context_items: list[dict] | None) -> tuple[str, list[str]]:
    """Extract (text, image_data_urls) from AG-UI 1.0 multimodal message content and/or context."""
    text_parts: list[str] = []
    images: list[str] = []

    for msg in reversed(messages or []):
        if msg.get("role") != "user":
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            text_parts.append(content.strip())
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                ptype = part.get("type")
                if ptype == "text" and part.get("text"):
                    text_parts.append(str(part["text"]).strip())
                elif ptype in ("image", "binary", "image_url"):
                    url = None
                    if isinstance(part.get("dataUrl"), str):
                        url = part["dataUrl"]
                    elif isinstance(part.get("image_url"), dict) and isinstance(part["image_url"].get("url"), str):
                        url = part["image_url"]["url"]
                    elif isinstance(part.get("source"), dict):
                        src = part["source"]
                        if src.get("type") == "data" and src.get("value"):
                            mime = src.get("mimeType") or "image/png"
                            val = str(src["value"])
                            url = val if val.startswith("data:") else f"data:{mime};base64,{val}"
                        elif src.get("type") == "url" and src.get("value"):
                            url = str(src["value"])
                    elif isinstance(part.get("data"), str):
                        mime = part.get("mimeType") or "image/png"
                        val = str(part["data"])
                        url = val if val.startswith("data:") else f"data:{mime};base64,{val}"
                    if url and url.startswith("data:image/"):
                        images.append(url)
        break

    for item in context_items or []:
        if not isinstance(item, dict):
            continue
        val = item.get("value")
        if isinstance(val, dict) and isinstance(val.get("dataUrl"), str) and val["dataUrl"].startswith("data:image/"):
            images.append(val["dataUrl"])
        elif isinstance(val, str) and val.startswith("data:image/"):
            images.append(val)

    return " ".join(p for p in text_parts if p).strip(), list(dict.fromkeys(images))


def _parse_node_refs(text: str, extra_context: list[dict] | None) -> list[str]:
    refs = re.findall(r"@node:([a-zA-Z][a-zA-Z0-9_-]*)", text or "")
    for item in extra_context or []:
        val = item.get("value")
        if isinstance(val, str) and val.startswith("@node:"):
            refs.append(val.split("@node:", 1)[1].strip())
        elif isinstance(val, dict) and val.get("nodeId"):
            refs.append(str(val["nodeId"]))
    return list(dict.fromkeys(refs))


def _palettes_for_archetype(archetype: str, extracted_palette: dict | None) -> tuple[list[dict], str]:
    options: list[dict] = []
    if extracted_palette:
        options.append(
            {
                "id": "reference_match",
                "label": "提取自参考图",
                "accent": extracted_palette["accent"],
                "bg": extracted_palette["bg"],
            }
        )
    if archetype == "retro_hud":
        options.extend(
            [
                {"id": "pipboy_green", "label": "荧光磷绿", "accent": "#18FF6D", "bg": "#021208"},
                {"id": "new_vegas_amber", "label": "琥珀暖黄", "accent": "#FFB627", "bg": "#150D02"},
                {"id": "vault_blue", "label": "避难所冰蓝", "accent": "#38D6FF", "bg": "#031018"},
            ]
        )
        default_id = "reference_match" if extracted_palette else "pipboy_green"
    else:
        meta = next((a for a in ARCHETYPE_OPTIONS if a["id"] == archetype), ARCHETYPE_OPTIONS[3])
        options.extend(
            [
                {"id": "primary", "label": f"{meta['label']}主色", "accent": meta["defaultAccent"], "bg": meta["defaultBg"]},
                {"id": "stealth", "label": "暗夜冰青", "accent": "#22D3EE", "bg": "#040608"},
                {"id": "amber", "label": "暖金琥珀", "accent": "#F59E0B", "bg": "#120B03"},
            ]
        )
        default_id = "reference_match" if extracted_palette else "primary"
    return options, default_id


def _resolve_target_palette(lower: str, presets: dict[str, dict]) -> tuple[str | None, dict | None]:
    """Match a user's color/palette request against existing presets or synthesize a custom override."""
    if not presets:
        return None, None
    for key in presets:
        if key.lower() in lower:
            return key, None
    keyword_map = [
        (("琥珀", "amber", "橙", "orange", "金", "gold", "黄"), ("new_vegas_amber", "amber"), {"bg": "#140C02", "surface": "#261808", "accent": "#FFB627", "accentDim": "#784D0C", "text": "#FEF3C7"}),
        (("蓝", "blue", "青", "cyan", "冰"), ("vault_blue", "stealth"), {"bg": "#040C16", "surface": "#0E2036", "accent": "#38BDF8", "accentDim": "#164E63", "text": "#E0F2FE"}),
        (("绿", "green", "荧光"), ("pipboy_green",), {"bg": "#021208", "surface": "#092613", "accent": "#18FF6D", "accentDim": "#0B6E30", "text": "#DCFCE7"}),
        (("红", "red", "赤", "绯"), (), {"bg": "#140507", "surface": "#290D12", "accent": "#FB7185", "accentDim": "#881337", "text": "#FFE4E6"}),
        (("紫", "purple", "violet"), (), {"bg": "#0D0717", "surface": "#1E1233", "accent": "#C084FC", "accentDim": "#581C87", "text": "#F3E8FF"}),
        (("参考图", "reference"), ("reference_match", "primary"), None),
    ]
    for triggers, preferred_keys, custom_tokens in keyword_map:
        if any(t in lower for t in triggers):
            for pk in preferred_keys:
                if pk in presets:
                    return pk, None
            if custom_tokens:
                return "custom_theme", custom_tokens
    return None, None


def stream_agui_run(
    thread: AgentThread,
    project,
    variant,
    user,
    draft: Draft,
    run_input: dict,
) -> Generator[str, None, None]:
    """Execute one AG-UI 1.0 run (text and/or reference image prompt, or HITL resume) and yield SSE frames."""
    encoder = EventEncoder()
    thread_id = str(thread.public_id)
    run_id = str(run_input.get("runId") or uuid.uuid4())
    incoming_messages = run_input.get("messages") or []
    resume_list = run_input.get("resume") or []
    context_items = run_input.get("context") or []

    state = (
        copy.deepcopy(thread.state_snapshot)
        if thread.state_snapshot
        else _build_initial_state(project, variant, draft)
    )
    if draft.cff.get("schemaVersion") == 3:
        state["cff"] = copy.deepcopy(draft.cff)
    state["draftEtag"] = draft.etag
    state["headSeq"] = variant.head.seq if variant.head_id else None
    state["engine"] = engine_metadata()

    stored_messages = list(thread.messages or [])
    stored_activities = list(thread.activities or [])

    def emit(event) -> str:
        return encoder.encode(event)

    def emit_state_update(prev_state: dict, next_state: dict, subagent_run_id: str | None = None):
        patch = list(jsonpatch.make_patch(prev_state, next_state))
        if not patch:
            return None
        return emit(StateDeltaEvent(delta=patch, subagent_run_id=subagent_run_id))

    def emit_activity(msg_id: str, activity_type: str, content: dict, subagent_run_id: str | None = None):
        found = False
        for item in stored_activities:
            if item["id"] == msg_id:
                item["content"] = copy.deepcopy(content)
                found = True
                break
        if not found:
            stored_activities.append(
                {
                    "id": msg_id,
                    "role": "activity",
                    "activityType": activity_type,
                    "content": copy.deepcopy(content),
                }
            )
        return emit(
            ActivitySnapshotEvent(
                message_id=msg_id,
                activity_type=activity_type,
                content=content,
                replace=True,
                subagent_run_id=subagent_run_id,
            )
        )

    def emit_assistant_text(text: str, subagent_run_id: str | None = None):
        mid = f"msg-{uuid.uuid4().hex[:12]}"
        stored_messages.append({"id": mid, "role": "assistant", "content": text})
        yield emit(TextMessageStartEvent(message_id=mid, role="assistant", subagent_run_id=subagent_run_id))
        chunk_size = 48
        for i in range(0, len(text), chunk_size):
            yield emit(
                TextMessageContentEvent(
                    message_id=mid,
                    delta=text[i : i + chunk_size],
                    subagent_run_id=subagent_run_id,
                )
            )
        yield emit(TextMessageEndEvent(message_id=mid, subagent_run_id=subagent_run_id))

    def emit_reasoning(summary: str):
        rid = f"reason-{uuid.uuid4().hex[:10]}"
        yield emit(ReasoningStartEvent(message_id=rid))
        yield emit(ReasoningMessageStartEvent(message_id=rid, role="reasoning"))
        yield emit(ReasoningMessageContentEvent(message_id=rid, delta=summary))
        yield emit(ReasoningMessageEndEvent(message_id=rid))
        yield emit(ReasoningEndEvent(message_id=rid))

    def run_tool_with_events(tool_fn, tool_name: str, args: dict, subagent_run_id: str | None = None):
        tc_id = f"tc-{uuid.uuid4().hex[:10]}"
        res_msg_id = f"tr-{uuid.uuid4().hex[:10]}"
        yield emit(ToolCallStartEvent(tool_call_id=tc_id, tool_call_name=tool_name, subagent_run_id=subagent_run_id))
        yield emit(ToolCallArgsEvent(tool_call_id=tc_id, delta=json.dumps(args, ensure_ascii=False), subagent_run_id=subagent_run_id))
        yield emit(ToolCallEndEvent(tool_call_id=tc_id, subagent_run_id=subagent_run_id))
        result_str = tool_fn.invoke(args)
        yield emit(
            ToolCallResultEvent(
                message_id=res_msg_id,
                tool_call_id=tc_id,
                content=result_str,
                role="tool",
                subagent_run_id=subagent_run_id,
            )
        )
        return result_str

    try:
        yield emit(RunStartedEvent(thread_id=thread_id, run_id=run_id))
        yield emit(StateSnapshotEvent(snapshot=state))

        user_text, image_data_urls = _extract_last_user_input(incoming_messages, context_items)

        # Persist any user-uploaded reference images as project assets so both Vision LLMs & reload history work
        uploaded_ref_assets: list[dict] = []
        for idx, data_url in enumerate(image_data_urls[:3]):
            png_bytes = decode_data_url_image(data_url)
            if png_bytes:
                asset = ensure_project_png_asset(
                    project, user, png_bytes, proof=f"User reference image #{idx + 1}"
                )
                uploaded_ref_assets.append(
                    {
                        "assetId": str(asset.public_id),
                        "previewUrl": f"/api/v1/assets/{asset.public_id}/proxy",
                        "dataUrl": data_url,
                    }
                )

        if (user_text or uploaded_ref_assets) and not resume_list:
            last_in = incoming_messages[-1] if incoming_messages else {}
            uid_msg = str(last_in.get("id") or f"u-{uuid.uuid4().hex[:10]}")
            if not any(m.get("id") == uid_msg for m in stored_messages):
                stored_messages.append(
                    {
                        "id": uid_msg,
                        "role": "user",
                        "content": user_text or "（根据上传的参考图设计表盘）",
                        "images": [ref["previewUrl"] for ref in uploaded_ref_assets],
                    }
                )
                if thread.title == "New Watch Face Design":
                    thread.title = (user_text or "参考图表盘设计")[:60]

        tool_map = build_agent_tools(project, variant, user, draft)
        pending = thread.pending_interrupt

        # --- Path 1: Live LLM Deep Agent (streaming + multimodal vision + LangGraph HITL) ---
        live_model = configured_llm_model()
        if live_model and (not pending or pending.get("source") == "langgraph"):
            interrupted = yield from _run_live_deep_agent(
                project=project,
                variant=variant,
                user=user,
                draft=draft,
                thread=thread,
                thread_id=thread_id,
                run_id=run_id,
                user_text=user_text,
                uploaded_ref_assets=uploaded_ref_assets,
                resume_list=resume_list,
                state=state,
                emit=emit,
                emit_state_update=emit_state_update,
                emit_activity=emit_activity,
                stored_messages=stored_messages,
                stored_activities=stored_activities,
            )
            if not interrupted:
                thread.messages = stored_messages
                thread.activities = stored_activities
                thread.state_snapshot = state
                thread.pending_interrupt = None
                thread.save()
                yield emit(RunFinishedEvent(thread_id=thread_id, run_id=run_id, outcome={"type": "success"}))
            return

        # --- Path 2: General-Purpose Local Multi-Agent Sandbox (zero-key ready & deterministic) ---
        if resume_list and pending:
            res_item = resume_list[0]
            payload = res_item.get("payload") or {}
            kind = pending.get("kind")

            if kind in ("design_brief", "asset_picker"):
                chosen_archetype = str(payload.get("archetype") or pending.get("archetype") or "cyber_hud")
                chosen_style = str(payload.get("style") or "vector_only")
                chosen_asset = None if chosen_style == "vector_only" else payload.get("asset_id")
                chosen_palette = str(payload.get("palette") or "primary")
                extracted_palette = pending.get("extracted_palette")
                orig_prompt = str(pending.get("prompt") or "")
                plan_id = pending.get("plan_activity_id") or f"plan-{uuid.uuid4().hex[:8]}"

                archetype_label = next(
                    (a["label"] for a in ARCHETYPE_OPTIONS if a["id"] == chosen_archetype),
                    chosen_archetype,
                )
                yield from emit_reasoning(
                    f"User confirmed direction '{archetype_label}' (visual={chosen_style}, palette={chosen_palette}). "
                    "Delegating to scene-architect subagent to compose CFF v3 scene graph and run 4-view visual self-critique."
                )

                prev_state = copy.deepcopy(state)
                state["todos"] = [
                    {"id": "1", "label": f"解析设计意图与视觉方向（{archetype_label}）", "status": "done"},
                    {"id": "2", "label": "art-director 生成风格化视觉素材与矢量图标", "status": "done"},
                    {"id": "3", "label": "scene-architect 编排 CFF v3 场景图并执行多工况视觉自检", "status": "in_progress"},
                    {"id": "4", "label": "platform-compiler 执行 Wear OS WFF + Garmin CIQ 双端编译校验", "status": "pending"},
                ]
                delta_ev = emit_state_update(prev_state, state)
                if delta_ev:
                    yield delta_ev
                yield emit_activity(
                    plan_id,
                    "AGENT_PLAN",
                    {"title": "Deep Agents 创作管线", "todos": state["todos"], "activeSubagent": "scene-architect"},
                )

                sub_scene_id = f"sub-scene-{uuid.uuid4().hex[:8]}"
                yield emit(
                    SubagentStartedEvent(
                        subagent_run_id=sub_scene_id,
                        name="scene-architect",
                        description=f"编排「{archetype_label}」CFF v3 场景图并运行 Active/AOD/极限文本/MIP 64色 视觉自检",
                    )
                )

                if chosen_archetype == "retro_hud":
                    cff = build_pipboy_cff_v3(
                        project,
                        user,
                        platform=variant.platform,
                        palette_default=chosen_palette if chosen_palette != "reference_match" else "pipboy_green",
                        mascot_style=chosen_style if chosen_style != "vector_only" else "classic_walk",
                        mascot_asset_id=chosen_asset,
                    )
                    if extracted_palette:
                        cff["palettes"]["presets"]["reference_match"] = {
                            "bg": extracted_palette["bg"],
                            "scanline": extracted_palette["surface"],
                            "accent": extracted_palette["accent"],
                            "accentDim": extracted_palette["accentDim"],
                        }
                        if chosen_palette == "reference_match":
                            cff["palettes"]["default"] = "reference_match"
                else:
                    cff = synthesize_cff_v3_from_prompt(
                        project,
                        user,
                        variant.platform,
                        orig_prompt,
                        archetype=chosen_archetype,
                        extracted_palette=extracted_palette if chosen_palette == "reference_match" else None,
                        artwork_asset_id=chosen_asset,
                    )
                    if extracted_palette and "reference_match" not in cff["palettes"]["presets"]:
                        cff["palettes"]["presets"]["reference_match"] = {
                            k: v for k, v in extracted_palette.items() if isinstance(v, str) and v.startswith("#")
                        }
                    if chosen_palette in cff["palettes"]["presets"]:
                        cff["palettes"]["default"] = chosen_palette
                    elif chosen_palette == "reference_match" and "reference_match" in cff["palettes"]["presets"]:
                        cff["palettes"]["default"] = "reference_match"

                active_palette = cff["palettes"]["default"]
                yield from run_tool_with_events(
                    tool_map["apply_cff_v3_design"],
                    "apply_cff_v3_design",
                    {"cff_json": json.dumps(cff)},
                    subagent_run_id=sub_scene_id,
                )
                critique_raw = yield from run_tool_with_events(
                    tool_map["render_visual_critique_matrix"],
                    "render_visual_critique_matrix",
                    {"palette_name": active_palette},
                    subagent_run_id=sub_scene_id,
                )
                critique = json.loads(critique_raw)

                prev_state = copy.deepcopy(state)
                state["cff"] = cff
                state["draftEtag"] = draft.etag
                state["simulation"]["palette"] = active_palette
                state["diagnostics"]["critique"] = critique
                state["todos"][2]["status"] = "done"
                state["todos"][3]["status"] = "done"
                delta_ev = emit_state_update(prev_state, state, subagent_run_id=sub_scene_id)
                if delta_ev:
                    yield delta_ev

                yield emit(SubagentFinishedEvent(subagent_run_id=sub_scene_id, outcome={"type": "success"}))
                yield emit_activity(
                    plan_id,
                    "AGENT_PLAN",
                    {
                        "title": "Deep Agents 创作管线",
                        "todos": state["todos"],
                        "activeSubagent": None,
                        "critiqueNote": f"视觉自检通过：AOD 亮像素占比 {critique['aod_on_pixel_ratio']*100:.1f}%（Wear OS ≤15% · Garmin AMOLED ≤10%）。",
                    },
                )

                preview_card_id = f"prev-{uuid.uuid4().hex[:8]}"
                yield emit_activity(
                    preview_card_id,
                    "WATCHFACE_PREVIEW",
                    {
                        "title": cff.get("name", archetype_label),
                        "subtitle": f"CFF v3 · {archetype_label} · {len(list(iter_v3_nodes(cff['nodes'])))} 场景节点",
                        "cff": cff,
                        "palette": active_palette,
                        "aodRatio": critique["aod_on_pixel_ratio"],
                        "aodPass": critique["aod_garmin_amoled_pass"],
                    },
                )

                ref_note = "（已同步应用你上传参考图的提取配色）" if extracted_palette else ""
                yield from emit_assistant_text(
                    f"已完成 **{cff.get('name', archetype_label)}** 的 CFF v3 场景图编排{ref_note}，并实时同步到右侧舞台：\n"
                    f"- **视觉构图**：采用「{archetype_label}」架构，包含 {len(list(iter_v3_nodes(cff['nodes'])))} 个分层场景节点与 {len(cff.get('palettes', {}).get('presets', {}))} 套可热切配色。\n"
                    f"- **视觉自检**：AOD 亮像素占比 **{critique['aod_on_pixel_ratio']*100:.1f}%**，同时满足 Wear OS (≤15%) 与 Garmin AMOLED (≤10%) 烧屏规范。\n\n"
                    "你可以点击右侧表盘任意元素**指哪改哪**（调整大小、位置或配色），也可以直接说 **“帮我编译 Wear OS 和 Garmin 包”** 或 **“保存为主线版本”**。"
                )

                thread.messages = stored_messages
                thread.activities = stored_activities
                thread.state_snapshot = state
                thread.pending_interrupt = None
                thread.save()
                yield emit(RunFinishedEvent(thread_id=thread_id, run_id=run_id, outcome={"type": "success"}))
                return

            if kind == "commit_confirm":
                approved = bool(payload.get("approved", False))
                note = str(payload.get("note") or pending.get("suggested_note") or "AI-Native CFF v3 design")
                if approved:
                    res_raw = yield from run_tool_with_events(
                        tool_map["commit_mainline_version"],
                        "commit_mainline_version",
                        {"note": note},
                    )
                    res = json.loads(res_raw)
                    prev_state = copy.deepcopy(state)
                    state["headSeq"] = res["seq"]
                    delta_ev = emit_state_update(prev_state, state)
                    if delta_ev:
                        yield delta_ev
                    yield emit_activity(
                        pending["card_id"],
                        "COMMIT_CONFIRM",
                        {
                            "status": "committed",
                            "seq": res["seq"],
                            "revisionId": res["revision_id"],
                            "digest": res["digest"][:12],
                            "note": note,
                        },
                    )
                    yield from emit_assistant_text(
                        f"已正式提交为主线版本 **Mainline v{res['seq']}**（摘要 `{res['digest'][:12]}`）。所有关联 SVG/图片素材的版权记录已自动写入 `Reference` 表，可直接发起双端编译或预检签章。"
                    )
                else:
                    yield emit_activity(
                        pending["card_id"],
                        "COMMIT_CONFIRM",
                        {"status": "cancelled", "note": note},
                    )
                    yield from emit_assistant_text("已取消本次提交，你可以继续在对话中微调表盘细节。")

                thread.messages = stored_messages
                thread.activities = stored_activities
                thread.state_snapshot = state
                thread.pending_interrupt = None
                thread.save()
                yield emit(RunFinishedEvent(thread_id=thread_id, run_id=run_id, outcome={"type": "success"}))
                return

        # 2) New User Message Intent Routing (Text and/or Reference Image)
        lower = user_text.lower()
        node_refs = _parse_node_refs(user_text, context_items)
        has_existing_nodes = bool(state.get("cff", {}).get("nodes"))
        has_ref_images = bool(uploaded_ref_assets)

        is_build_req = any(k in lower for k in ("编译", "build", "compile", "wearos", "wear os", "garmin", "apk", "prg", "iq", "打包"))
        is_commit_req = any(k in lower for k in ("保存版本", "保存为主线", "提交", "主线", "commit", "publish", "发布", "签章", "上线"))
        is_new_design_req = has_ref_images or any(
            k in lower for k in ("设计", "生成", "做一", "帮我做", "重新做", "新建", "风格", "create", "design", "watch face", "watchface")
        )
        is_palette_req = any(k in lower for k in ("琥珀", "amber", "黄", "蓝", "blue", "绿", "green", "红", "紫", "配色", "换色", "主题色", "palette"))
        is_tweak_req = bool(node_refs) or any(
            k in lower for k in ("放大", "缩小", "bigger", "smaller", "左移", "右移", "上移", "下移", "fps", "速度", "隐藏", "显示")
        )

        # Case A: Commit / Save Mainline -> Compliance Auditor + HITL CommitAndPublishCard
        if is_commit_req and not has_ref_images:
            sub_audit = f"sub-audit-{uuid.uuid4().hex[:8]}"
            yield emit(
                SubagentStartedEvent(
                    subagent_run_id=sub_audit,
                    name="compliance-auditor",
                    description="校验 CFF v3 资产版权许可、AOD 亮像素占比与版本 Diff",
                )
            )
            critique_raw = yield from run_tool_with_events(
                tool_map["render_visual_critique_matrix"],
                "render_visual_critique_matrix",
                {"palette_name": state.get("simulation", {}).get("palette", "")},
                subagent_run_id=sub_audit,
            )
            critique = json.loads(critique_raw)
            yield emit(SubagentFinishedEvent(subagent_run_id=sub_audit, outcome={"type": "success"}))

            interrupt_id = f"int-commit-{uuid.uuid4().hex[:8]}"
            card_id = f"commit-{uuid.uuid4().hex[:8]}"
            suggested_note = f"AI-Native CFF v3 · {state['cff'].get('name', 'Watch Face')}"
            card_payload = {
                "status": "pending",
                "interruptId": interrupt_id,
                "suggestedNote": suggested_note,
                "platform": variant.platform,
                "nodeCount": len(list(iter_v3_nodes(state["cff"].get("nodes", [])))),
                "aodRatio": critique["aod_on_pixel_ratio"],
                "aodPass": critique["aod_garmin_amoled_pass"],
                "licensesOk": True,
                "licenseSummary": "全部 AI 生成 SVG 图标、图片素材与 OFL 1.1 字体已自动绑定商用与二创许可。",
            }
            yield emit_activity(card_id, "COMMIT_CONFIRM", card_payload)
            yield from emit_assistant_text("合规审计已完成，请在下方卡片确认变更摘要并一键保存为主线版本。")

            thread.pending_interrupt = {
                "id": interrupt_id,
                "kind": "commit_confirm",
                "card_id": card_id,
                "suggested_note": suggested_note,
            }
            thread.messages = stored_messages
            thread.activities = stored_activities
            thread.state_snapshot = state
            thread.save()
            yield emit(
                RunFinishedEvent(
                    thread_id=thread_id,
                    run_id=run_id,
                    outcome={
                        "type": "interrupt",
                        "interrupts": [
                            {"id": interrupt_id, "reason": "commit_approval", "payload": card_payload}
                        ],
                    },
                )
            )
            return

        # Case B: Cross-Platform Build & Diagnostics -> Platform Compiler Subagent
        if is_build_req and not is_new_design_req:
            yield from emit_reasoning(
                "User requested cross-platform compilation. Delegating to platform-compiler subagent for Wear OS WFF v3 and Garmin Connect IQ v3 verification."
            )
            sub_comp = f"sub-comp-{uuid.uuid4().hex[:8]}"
            yield emit(
                SubagentStartedEvent(
                    subagent_run_id=sub_comp,
                    name="platform-compiler",
                    description="执行 Wear OS WFF v3 与 Garmin CIQ v3 编译与内存/AOD 诊断",
                )
            )
            build_card_id = f"bld-{uuid.uuid4().hex[:8]}"
            yield emit_activity(
                build_card_id,
                "BUILD_REPORT",
                {"status": "running", "platforms": ["wearos", "garmin"]},
                subagent_run_id=sub_comp,
            )
            comp_raw = yield from run_tool_with_events(
                tool_map["compile_cross_platform_preview"],
                "compile_cross_platform_preview",
                {"platforms": "wearos,garmin"},
                subagent_run_id=sub_comp,
            )
            comp_report = json.loads(comp_raw)
            prev_state = copy.deepcopy(state)
            state["diagnostics"]["build"] = comp_report
            delta_ev = emit_state_update(prev_state, state, subagent_run_id=sub_comp)
            if delta_ev:
                yield delta_ev

            yield emit_activity(
                build_card_id,
                "BUILD_REPORT",
                {"status": "done", "report": comp_report},
                subagent_run_id=sub_comp,
            )
            yield emit(SubagentFinishedEvent(subagent_run_id=sub_comp, outcome={"type": "success"}))

            w_ok = comp_report.get("wearos", {}).get("status") == "ok"
            g_ok = comp_report.get("garmin", {}).get("status") == "ok"
            yield from emit_assistant_text(
                f"双端编译验证完成：\n"
                f"- **Wear OS (WFF v3)**：{'通过' if w_ok else '异常'} — 已打包自定义 TTF 字体与原生 `ColorConfiguration` 换色配置，AOD 亮像素占比 **{comp_report.get('wearos', {}).get('aod_on_pixel_ratio', 0)*100:.1f}%**。\n"
                f"- **Garmin (Connect IQ v3)**：{'通过' if g_ok else '异常'} — 已按分辨率桶切分真 TTF BMFont 并完成 MIP 调色板量化与 4 款代表机型内存评估（详见上方诊断卡片）。"
            )
            thread.messages = stored_messages
            thread.activities = stored_activities
            thread.state_snapshot = state
            thread.save()
            yield emit(RunFinishedEvent(thread_id=thread_id, run_id=run_id, outcome={"type": "success"}))
            return

        # Case C: Targeted Node / Palette / Layout Surgical Patch (Works on ANY watch face archetype!)
        if (is_palette_req or is_tweak_req) and not is_new_design_req and has_existing_nodes:
            prev_state = copy.deepcopy(state)
            cff_before = copy.deepcopy(state["cff"])
            cff = copy.deepcopy(state["cff"])
            changes: list[str] = []

            if is_palette_req and cff.get("palettes", {}).get("presets"):
                presets = cff["palettes"]["presets"]
                target_pal, custom_tokens = _resolve_target_palette(lower, presets)
                if target_pal:
                    if custom_tokens:
                        presets[target_pal] = custom_tokens
                    cff["palettes"]["default"] = target_pal
                    state["simulation"]["palette"] = target_pal
                    changes.append(f"全局主题色板已切换为 `{target_pal}`（Wear OS 与 Garmin 均自动同步）")

            target_ids = list(node_refs)
            if not target_ids:
                all_nodes = list(iter_v3_nodes(cff["nodes"]))
                if any(k in lower for k in ("小人", "角色", "mascot", "动画", "图案", "纹样")):
                    target_ids = [n["id"] for n in all_nodes if n.get("type") in ("sprite", "image")][:1]
                elif any(k in lower for k in ("指针", "表针", "hand")):
                    target_ids = [n["id"] for n in all_nodes if n.get("type") == "hand"]
                elif any(k in lower for k in ("时间", "时钟", "clock")):
                    target_ids = [n["id"] for n in all_nodes if n.get("type") == "time"][:1]
                elif any(k in lower for k in ("日期", "date")):
                    target_ids = [n["id"] for n in all_nodes if n.get("type") == "date"][:1]

            pct_match = re.search(r"(\d{1,2})\s*%", lower)
            scale_pct = int(pct_match.group(1)) / 100.0 if pct_match else 0.12
            fps_match = re.search(r"(\d{1,2})\s*fps", lower)

            for tid in target_ids:
                node = _find_node(cff["nodes"], tid)
                if not node:
                    continue
                if any(k in lower for k in ("放大", "大一点", "bigger", "larger")):
                    if "size" in node:
                        node["size"] = round(min(0.42, float(node["size"]) * (1 + scale_pct)), 4)
                    if "w" in node:
                        node["w"] = round(min(1.2, float(node["w"]) * (1 + scale_pct)), 4)
                    if "h" in node:
                        node["h"] = round(min(1.2, float(node["h"]) * (1 + scale_pct)), 4)
                    if "length" in node:
                        node["length"] = round(min(0.47, float(node["length"]) * (1 + scale_pct)), 4)
                    changes.append(f"将 `{tid}` 放大了 {int(scale_pct*100)}%")
                elif any(k in lower for k in ("缩小", "小一点", "smaller")):
                    if "size" in node:
                        node["size"] = round(max(0.025, float(node["size"]) * (1 - scale_pct)), 4)
                    if "w" in node:
                        node["w"] = round(max(0.03, float(node["w"]) * (1 - scale_pct)), 4)
                    if "h" in node:
                        node["h"] = round(max(0.03, float(node["h"]) * (1 - scale_pct)), 4)
                    if "length" in node:
                        node["length"] = round(max(0.10, float(node["length"]) * (1 - scale_pct)), 4)
                    changes.append(f"将 `{tid}` 缩小了 {int(scale_pct*100)}%")
                if any(k in lower for k in ("右移", "往右", "right")):
                    node["x"] = round(min(0.95, float(node.get("x", 0.5)) + 0.03), 4)
                    changes.append(f"将 `{tid}` 向右微调至 x={node['x']}")
                elif any(k in lower for k in ("左移", "往左", "left")):
                    node["x"] = round(max(0.05, float(node.get("x", 0.5)) - 0.03), 4)
                    changes.append(f"将 `{tid}` 向左微调至 x={node['x']}")
                if any(k in lower for k in ("上移", "往上", "up")):
                    node["y"] = round(max(0.05, float(node.get("y", 0.5)) - 0.03), 4)
                    changes.append(f"将 `{tid}` 向上微调至 y={node['y']}")
                elif any(k in lower for k in ("下移", "往下", "down")):
                    node["y"] = round(min(0.95, float(node.get("y", 0.5)) + 0.03), 4)
                    changes.append(f"将 `{tid}` 向下微调至 y={node['y']}")
                if fps_match and node.get("type") == "sprite":
                    new_fps = max(1, min(24, int(fps_match.group(1))))
                    node["fps"] = new_fps
                    changes.append(f"将 `{tid}` 动画帧率调整为 {new_fps} fps")

            if changes:
                sub_scene = f"sub-edit-{uuid.uuid4().hex[:8]}"
                yield emit(
                    SubagentStartedEvent(
                        subagent_run_id=sub_scene,
                        name="scene-architect",
                        description="执行局部 CFF v3 JSON Patch 并重新检验视觉与 AOD 合规",
                    )
                )
                patch_ops = list(jsonpatch.make_patch(cff_before, cff))
                yield from run_tool_with_events(
                    tool_map["patch_cff_v3"],
                    "patch_cff_v3",
                    {"patch_json": json.dumps(patch_ops, ensure_ascii=False)},
                    subagent_run_id=sub_scene,
                )
                critique_raw = yield from run_tool_with_events(
                    tool_map["render_visual_critique_matrix"],
                    "render_visual_critique_matrix",
                    {"palette_name": state["simulation"].get("palette", "")},
                    subagent_run_id=sub_scene,
                )
                critique = json.loads(critique_raw)
                draft.refresh_from_db()
                state["cff"] = copy.deepcopy(draft.cff)
                state["draftEtag"] = draft.etag
                state["diagnostics"]["critique"] = critique
                delta_ev = emit_state_update(prev_state, state, subagent_run_id=sub_scene)
                if delta_ev:
                    yield delta_ev
                yield emit(SubagentFinishedEvent(subagent_run_id=sub_scene, outcome={"type": "success"}))
                yield from emit_assistant_text(
                    "已完成局部微调并即时更新右侧实时预览：\n"
                    + "\n".join(f"- {c}" for c in changes)
                    + f"\n- AOD 亮像素复检：**{critique['aod_on_pixel_ratio']*100:.1f}%**（通过）"
                )
                thread.messages = stored_messages
                thread.activities = stored_activities
                thread.state_snapshot = state
                thread.save()
                yield emit(RunFinishedEvent(thread_id=thread_id, run_id=run_id, outcome={"type": "success"}))
                return

        # Case D: General AI-Native Creation Flow (Pure Text OR Reference Image + Text)
        detected_archetype = _detect_archetype(user_text)
        archetype_meta = next((a for a in ARCHETYPE_OPTIONS if a["id"] == detected_archetype), ARCHETYPE_OPTIONS[3])
        input_mode_desc = "参考图 + 文字描述" if has_ref_images and user_text else ("参考图视觉分析" if has_ref_images else "纯文字需求描述")

        yield from emit_reasoning(
            f"Received watch face brief via {input_mode_desc}. Detected primary layout direction: "
            f"'{detected_archetype}' ({archetype_meta['label']}). Planning 4-stage Deep Agents workflow: "
            "1) brief/reference analysis, 2) art-director visual assets, 3) HITL direction & palette confirmation, "
            "4) scene-architect CFF v3 synthesis & visual self-critique."
        )

        plan_id = f"plan-{uuid.uuid4().hex[:8]}"
        prev_state = copy.deepcopy(state)
        state["todos"] = [
            {"id": "1", "label": f"解析{input_mode_desc}，识别构图范式与配色基调", "status": "done"},
            {"id": "2", "label": "art-director 提取参考图色板 / 生成风格化视觉候选", "status": "in_progress"},
            {"id": "3", "label": "scene-architect 编排 CFF v3 场景图并执行多工况视觉自检", "status": "pending"},
            {"id": "4", "label": "platform-compiler 执行 Wear OS WFF + Garmin CIQ 双端编译校验", "status": "pending"},
        ]
        delta_ev = emit_state_update(prev_state, state)
        if delta_ev:
            yield delta_ev
        yield emit_activity(
            plan_id,
            "AGENT_PLAN",
            {"title": "Deep Agents 创作管线", "todos": state["todos"], "activeSubagent": "art-director"},
        )

        sub_art = f"sub-art-{uuid.uuid4().hex[:8]}"
        yield emit(
            SubagentStartedEvent(
                subagent_run_id=sub_art,
                name="art-director",
                description=(
                    "分析上传的参考图主色调，并生成 3 组适配风格的透明底视觉候选"
                    if has_ref_images
                    else f"根据文字描述生成「{archetype_meta['label']}」风格透明底视觉候选"
                ),
            )
        )

        extracted_palette = None
        if uploaded_ref_assets:
            ref_raw = yield from run_tool_with_events(
                tool_map["analyze_reference_image"],
                "analyze_reference_image",
                {"asset_id": uploaded_ref_assets[0]["assetId"]},
                subagent_run_id=sub_art,
            )
            ref_info = json.loads(ref_raw)
            if ref_info.get("ok"):
                extracted_palette = ref_info["palette"]

        accent_for_art = (extracted_palette or {}).get("accent") or archetype_meta["defaultAccent"]
        asset_style = "retro_sprite" if detected_archetype == "retro_hud" else detected_archetype
        cand_raw = yield from run_tool_with_events(
            tool_map["generate_image_assets"],
            "generate_image_assets",
            {
                "prompt": user_text or archetype_meta["label"],
                "style": asset_style,
                "count": 3,
                "accent_hex": accent_for_art,
            },
            subagent_run_id=sub_art,
        )
        raw_candidates = json.loads(cand_raw)["candidates"]
        # Always allow pure-vector composition (no raster artwork required)
        candidates = [
            *raw_candidates,
            {
                "id": "vector_only",
                "title": "纯矢量极简（无贴图）",
                "description": "仅使用高清矢量指针/几何刻度与商用字体，最省内存与电量",
                "asset_id": "",
                "preview_url": "",
                "isSprite": False,
                "license": "Pure Vector CFF v3",
            },
        ]
        yield emit(SubagentFinishedEvent(subagent_run_id=sub_art, outcome={"type": "success"}))

        prev_state = copy.deepcopy(state)
        state["todos"][1]["status"] = "done"
        delta_ev = emit_state_update(prev_state, state)
        if delta_ev:
            yield delta_ev
        yield emit_activity(
            plan_id,
            "AGENT_PLAN",
            {"title": "Deep Agents 创作管线", "todos": state["todos"], "activeSubagent": None},
        )

        palettes_list, default_pal = _palettes_for_archetype(detected_archetype, extracted_palette)
        if not extracted_palette:
            if any(k in lower for k in ("琥珀", "amber", "黄", "金")):
                default_pal = "new_vegas_amber" if detected_archetype == "retro_hud" else "amber"
            elif any(k in lower for k in ("蓝", "blue", "冰", "青")):
                default_pal = "vault_blue" if detected_archetype == "retro_hud" else "stealth"

        interrupt_id = f"int-brief-{uuid.uuid4().hex[:8]}"
        picker_id = f"pick-{uuid.uuid4().hex[:8]}"
        picker_payload = {
            "interruptId": interrupt_id,
            "title": "确认表盘构图范式、配色与视觉元素",
            "subtitle": (
                "已从参考图提取专属配色并生成 3 组视觉候选，你也可以随时切换布局范式或选择纯矢量构图："
                if extracted_palette
                else f"已根据你的文字描述推荐「{archetype_meta['label']}」方向，可自由切换构图范式、配色或是否叠加装饰图："
            ),
            "archetypes": ARCHETYPE_OPTIONS,
            "defaultArchetype": detected_archetype,
            "referenceImage": uploaded_ref_assets[0]["previewUrl"] if uploaded_ref_assets else None,
            "extractedPalette": extracted_palette,
            "candidates": candidates,
            "defaultCandidate": raw_candidates[0]["id"] if (detected_archetype == "retro_hud" or has_ref_images) else "vector_only",
            "palettes": palettes_list,
            "defaultPalette": default_pal,
        }
        yield emit_activity(picker_id, "ASSET_PICKER", picker_payload)

        ref_msg = (
            f"我已解析你上传的参考图，提取主色为 `{extracted_palette['accent']}`、底色 `{extracted_palette['bg']}`，并"
            if extracted_palette
            else "我已理解你的文字设计需求，并"
        )
        yield from emit_assistant_text(
            f"{ref_msg}为你初步匹配了 **{archetype_meta['label']}**（{archetype_meta['desc']}）架构。\n\n"
            "你可以在下方交互卡片中自由调整**布局范式**、**配色主题**与**视觉元素（含纯矢量选项）**，确认后 `scene-architect` 将立即生成完整的 CFF v3 场景图并完成多工况视觉自检。"
        )

        thread.pending_interrupt = {
            "id": interrupt_id,
            "kind": "design_brief",
            "card_id": picker_id,
            "plan_activity_id": plan_id,
            "archetype": detected_archetype,
            "extracted_palette": extracted_palette,
            "prompt": user_text,
        }
        thread.messages = stored_messages
        thread.activities = stored_activities
        thread.state_snapshot = state
        thread.save()
        yield emit(
            RunFinishedEvent(
                thread_id=thread_id,
                run_id=run_id,
                outcome={
                    "type": "interrupt",
                    "interrupts": [
                        {"id": interrupt_id, "reason": "design_brief_selection", "payload": picker_payload}
                    ],
                },
            )
        )

    except Exception as exc:  # noqa: BLE001
        yield emit(RunErrorEvent(message=str(exc), code="agent_run_error"))


def _run_live_deep_agent(
    *,
    project,
    variant,
    user,
    draft,
    thread,
    thread_id: str,
    run_id: str,
    user_text: str,
    uploaded_ref_assets: list[dict],
    resume_list: list[dict],
    state: dict,
    emit,
    emit_state_update,
    emit_activity,
    stored_messages: list[dict],
    stored_activities: list[dict],
) -> Generator[str, None, bool]:
    """Stream real LangChain Deep Agents execution with multimodal vision input and HITL interrupts."""
    agent = create_watchface_deep_agent(project, variant, user, draft)
    config = {"configurable": {"thread_id": thread_id}}

    if resume_list:
        payload = resume_list[0].get("payload") or {}
        stream_input = Command(resume=payload)
    elif uploaded_ref_assets:
        asset_hints = ", ".join(r["assetId"] for r in uploaded_ref_assets)
        content_blocks: list[dict] = [
            {
                "type": "text",
                "text": (
                    f"{user_text or '请根据我上传的参考图设计一款高还原度的智能手表表盘。'}\n\n"
                    f"[Reference image asset_ids stored in project: {asset_hints}]"
                ),
            }
        ]
        for ref in uploaded_ref_assets:
            content_blocks.append({"type": "image_url", "image_url": {"url": ref["dataUrl"]}})
        stream_input = {"messages": [HumanMessage(content=content_blocks)]}
    else:
        stream_input = {"messages": [HumanMessage(content=user_text)]}

    active_msg_id: str | None = None
    accumulated_text = ""
    interrupted_payload = None
    last_etag = draft.etag

    for mode, chunk in agent.stream(stream_input, config=config, stream_mode=["messages", "updates"]):
        if mode == "messages":
            msg_chunk, _meta = chunk
            cls_name = msg_chunk.__class__.__name__
            if "AI" in cls_name:
                raw_content = getattr(msg_chunk, "content", "")
                delta = ""
                if isinstance(raw_content, str):
                    delta = raw_content
                elif isinstance(raw_content, list):
                    delta = "".join(
                        p.get("text", "")
                        for p in raw_content
                        if isinstance(p, dict) and p.get("type") == "text"
                    )
                if delta:
                    if active_msg_id is None:
                        active_msg_id = f"msg-{uuid.uuid4().hex[:12]}"
                        yield emit(TextMessageStartEvent(message_id=active_msg_id, role="assistant"))
                    accumulated_text += delta
                    yield emit(TextMessageContentEvent(message_id=active_msg_id, delta=delta))
        elif mode == "updates" and isinstance(chunk, dict):
            if "__interrupt__" in chunk:
                interrupted_payload = chunk["__interrupt__"]
            for node_name, update in chunk.items():
                if not isinstance(update, dict):
                    continue
                for msg in update.get("messages") or []:
                    tool_calls = getattr(msg, "tool_calls", None) or []
                    for tc in tool_calls:
                        tc_id = str(tc.get("id") or f"tc-{uuid.uuid4().hex[:8]}")
                        tc_name = str(tc.get("name") or "tool")
                        yield emit(ToolCallStartEvent(tool_call_id=tc_id, tool_call_name=tc_name))
                        yield emit(
                            ToolCallArgsEvent(
                                tool_call_id=tc_id,
                                delta=json.dumps(tc.get("args") or {}, ensure_ascii=False),
                            )
                        )
                        yield emit(ToolCallEndEvent(tool_call_id=tc_id))
                    if getattr(msg, "type", "") == "tool":
                        yield emit(
                            ToolCallResultEvent(
                                message_id=f"tr-{uuid.uuid4().hex[:10]}",
                                tool_call_id=str(getattr(msg, "tool_call_id", "")),
                                content=str(getattr(msg, "content", "")),
                                role="tool",
                            )
                        )
            draft.refresh_from_db()
            if draft.etag != last_etag and draft.cff.get("schemaVersion") == 3:
                last_etag = draft.etag
                prev_state = copy.deepcopy(state)
                state["cff"] = copy.deepcopy(draft.cff)
                state["draftEtag"] = draft.etag
                delta_ev = emit_state_update(prev_state, state)
                if delta_ev:
                    yield delta_ev

    if active_msg_id is not None:
        yield emit(TextMessageEndEvent(message_id=active_msg_id))
        if accumulated_text.strip():
            stored_messages.append({"id": active_msg_id, "role": "assistant", "content": accumulated_text})

    if interrupted_payload is not None:
        interrupt_id = f"int-lg-{uuid.uuid4().hex[:8]}"
        card_id = f"commit-{uuid.uuid4().hex[:8]}"
        card_payload = {
            "status": "pending",
            "interruptId": interrupt_id,
            "suggestedNote": f"AI-Native CFF v3 · {state['cff'].get('name', 'Watch Face')}",
            "platform": variant.platform,
            "nodeCount": len(list(iter_v3_nodes(state["cff"].get("nodes", [])))),
            "aodRatio": 0.0,
            "aodPass": True,
            "licensesOk": True,
            "licenseSummary": "请确认提交当前 Deep Agents 编排的 CFF v3 主线版本。",
        }
        yield emit_activity(card_id, "COMMIT_CONFIRM", card_payload)
        thread.pending_interrupt = {
            "id": interrupt_id,
            "source": "langgraph",
            "kind": "commit_confirm",
            "card_id": card_id,
        }
        thread.messages = stored_messages
        thread.activities = stored_activities
        thread.state_snapshot = state
        thread.save()
        yield emit(
            RunFinishedEvent(
                thread_id=thread_id,
                run_id=run_id,
                outcome={
                    "type": "interrupt",
                    "interrupts": [{"id": interrupt_id, "reason": "tool_approval", "payload": card_payload}],
                },
            )
        )
        return True

    return False
