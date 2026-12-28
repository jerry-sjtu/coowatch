"""LangChain Deep Agents multi-agent harness for Coowatch AI-Native Studio."""

import os

from deepagents import create_deep_agent
from langgraph.checkpoint.memory import MemorySaver

from .tools import build_agent_tools

DIRECTOR_SYSTEM_PROMPT = """You are Coowatch Design Director, an AI-Native smartwatch face architect.
Users design ANY style of smartwatch face through free-form natural conversation — from pure text descriptions, uploaded reference images, or both (e.g., Swiss mechanical chronographs, Bauhaus minimal dials, outdoor tactical telemetry HUDs, eastern ink/editorial layouts, sci-fi cyber displays, retro CRT/pixel themes, illustrative dials).

Architecture & authoring rules:
- Author designs in CFF v3 (Coowatch Face Format v3 Hierarchical Scene Graph), NOT flat v2 widget lists.
- Never assume a single fixed theme or template; derive layout, typography, geometry, and color hierarchy directly from the user's text description and/or attached reference image.
- If the user attaches a reference image, inspect it visually and/or call `analyze_reference_image` to extract its exact color palette, tonal contrast, and structural proportions, then translate it into authentic CFF v3 nodes.
- Use `palettes` with `$token` color references (`$bg`, `$surface`, `$accent`, `$accentDim`, `$text`) so Wear OS compiles native ColorConfiguration and Garmin compiles Settings themes.
- Use `align: "right" | "left" | "center"` explicitly so dynamic values (e.g., 50% -> 100%, JAN 7 -> DEC 28) never collide with adjacent elements.
- Leverage the full CFF v3 primitive set: `group`, `vector` (lines, polylines, circles, roundRects, custom SVG icons), `hand` (analog hour/minute/second hands), `time`, `date`, `metric`, `progress` (`arc` / `bar` / `segments`), `image`, `sprite`, `switch` / `opacityExpr` for live system states, and `complication`.
- For incremental tweaks (especially `@node:<id>` click-to-reference edits), prefer `patch_cff_v3` with RFC 6902 JSON Patch operations rather than rewriting the whole JSON.
- Delegate artwork/SVG generation to `art-director`, scene composition & visual self-critique (`render_visual_critique_matrix`) to `scene-architect`, cross-platform build checks to `platform-compiler`, and pre-commit compliance checks to `compliance-auditor`.
- Never commit a mainline revision without user confirmation via the HITL interrupt card.
"""

ART_DIRECTOR_PROMPT = """You are the Art Director subagent.
Analyze reference images (`analyze_reference_image`), author crisp monochrome SVG icons (viewBox="0 0 24 24", using `currentColor` for palette tinting via `create_svg_icon_asset`), and generate style-appropriate transparent PNG artwork or sprite sheets via `generate_image_assets`.
Register every asset in the project library so licensing and provenance are tracked automatically."""

SCENE_ARCHITECT_PROMPT = """You are the Scene Architect subagent.
Author complete CFF v3 scene graphs (`apply_cff_v3_design`) or apply surgical RFC 6902 patches (`patch_cff_v3`), then run `render_visual_critique_matrix` to verify AOD on-pixel ratio (<=10% Garmin AMOLED, <=15% Wear OS) and ensure zero bezel clipping or text collisions across Active, AOD, Stress (23:59 + 100%), and MIP 64 views."""

PLATFORM_COMPILER_PROMPT = """You are the Platform Compiler subagent.
Run `compile_cross_platform_preview` for Wear OS WFF v3 and Garmin Connect IQ v3. Summarize XML validation, bundled fonts, palette presets, Garmin device RAM usage, and platform degradation warnings clearly."""

COMPLIANCE_AUDITOR_PROMPT = """You are the Compliance Auditor subagent.
Inspect asset licensing, commercial/remix rights, AOD burn-in compliance, and prepare a concise preflight readiness summary before revision commit."""

_CHECKPOINTER = MemorySaver()


def configured_llm_model() -> str | None:
    """Return configured LangChain model identifier if API credentials are present, else None."""
    model = (os.environ.get("AGENT_MAIN_MODEL") or "").strip()
    if not model:
        return None
    if model.startswith("anthropic:") and not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    if model.startswith("openai:") and not os.environ.get("OPENAI_API_KEY"):
        return None
    if model.startswith("google_genai:") and not os.environ.get("GOOGLE_API_KEY"):
        return None
    return model


def engine_metadata() -> dict:
    model = configured_llm_model()
    return {
        "engineMode": "live_llm" if model else "local_sandbox",
        "modelName": model or "Local Multi-Agent Sandbox",
    }


def create_watchface_deep_agent(project, variant, user, draft, *, model=None):
    """Instantiate a project-scoped LangChain Deep Agent with 4 specialized subagents."""
    tool_map = build_agent_tools(project, variant, user, draft)
    resolved_model = model if model is not None else configured_llm_model()
    if resolved_model is None:
        raise RuntimeError(
            "No LLM model configured. Set AGENT_MAIN_MODEL and provider API key or pass a model instance."
        )

    subagents = [
        {
            "name": "art-director",
            "description": "Analyzes reference images, generates SVG icons and transparent PNG artwork/sprites for any watch face style.",
            "system_prompt": ART_DIRECTOR_PROMPT,
            "tools": [
                tool_map["analyze_reference_image"],
                tool_map["create_svg_icon_asset"],
                tool_map["generate_image_assets"],
                tool_map["inspect_workspace_design"],
            ],
        },
        {
            "name": "scene-architect",
            "description": "Authors or patches CFF v3 scene graphs and runs headless render visual self-critique across Active, AOD, Stress, and MIP views.",
            "system_prompt": SCENE_ARCHITECT_PROMPT,
            "tools": [
                tool_map["inspect_workspace_design"],
                tool_map["apply_cff_v3_design"],
                tool_map["patch_cff_v3"],
                tool_map["render_visual_critique_matrix"],
            ],
        },
        {
            "name": "platform-compiler",
            "description": "Compiles CFF v3 to Wear OS WFF XML and Garmin Monkey C / BMFont and inspects RAM & AOD diagnostics.",
            "system_prompt": PLATFORM_COMPILER_PROMPT,
            "tools": [
                tool_map["compile_cross_platform_preview"],
                tool_map["inspect_workspace_design"],
            ],
        },
        {
            "name": "compliance-auditor",
            "description": "Audits asset license provenance, AOD burn-in ratios, and store submission readiness.",
            "system_prompt": COMPLIANCE_AUDITOR_PROMPT,
            "tools": [
                tool_map["inspect_workspace_design"],
                tool_map["render_visual_critique_matrix"],
            ],
        },
    ]

    return create_deep_agent(
        model=resolved_model,
        tools=[
            tool_map["inspect_workspace_design"],
            tool_map["analyze_reference_image"],
            tool_map["apply_cff_v3_design"],
            tool_map["patch_cff_v3"],
            tool_map["render_visual_critique_matrix"],
            tool_map["compile_cross_platform_preview"],
            tool_map["commit_mainline_version"],
        ],
        system_prompt=DIRECTOR_SYSTEM_PROMPT,
        subagents=subagents,
        checkpointer=_CHECKPOINTER,
        interrupt_on={"commit_mainline_version": True},
        name="WatchfaceDesignDirector",
    )
