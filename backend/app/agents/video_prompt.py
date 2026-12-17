"""AI Video Prompt Pack agent: synthesizes Strategy + Brief + Creative into scene prompts."""

from typing import Callable, Optional

from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel, Field

from app.llm.factory import structured_model


class VideoScenePrompt(BaseModel):
    scene_number: int = Field(ge=1)
    duration_seconds: int = Field(default=8, ge=2, le=120)
    visual_prompt: str = Field(min_length=1, max_length=1000)
    voiceover: str = Field(default="", max_length=1000)
    on_screen_text: str = Field(default="", max_length=200)


class VideoPromptPack(BaseModel):
    hook: str = Field(min_length=1, max_length=500)
    aspect_ratio: str = Field(default="16:9", max_length=16)
    target_duration_seconds: int = Field(default=60, ge=8, le=1800)
    style_direction: str = Field(default="", max_length=600)
    voiceover_script: str = Field(default="", max_length=6000)
    scenes: list[VideoScenePrompt] = Field(min_length=1, max_length=16)
    export_prompt: str = Field(min_length=1, max_length=4000)


_SYSTEM = (
    "You are an AI video director. Synthesize the channel strategy, production brief, and "
    "creative package into a cohesive, production-ready Video Prompt Pack that can be pasted "
    "directly into AI video generators (Veo, Runway, HeyGen, Kling, CapCut)."
)

_HUMAN = """Channel context:
{context}

Video idea:
- Title: {title}
- Hook: {hook}
- Format: {format}
- Keywords: {keywords}

Creative package (may be empty):
{creative}

Production brief (may be empty):
{brief}

Requested aspect ratio: {aspect_ratio}
Target duration (seconds): {duration_seconds}

Produce:
1. A sharp opening hook.
2. Clear visual style direction consistent with the channel.
3. Full voiceover script.
4. 4 to 8 sequential scenes (scene_number, duration_seconds, detailed visual_prompt, voiceover, on_screen_text).
5. A single consolidated export_prompt ready to copy-paste into Veo / Runway / HeyGen / Kling / CapCut."""


class VideoPromptAgent:
    def __init__(self, model: Optional[Callable] = None):
        self._model = model

    def generate(
        self,
        context: str,
        idea: dict,
        brief_body: Optional[dict] = None,
        aspect_ratio: str = "16:9",
        duration_seconds: int = 60,
    ) -> VideoPromptPack:
        prompt = ChatPromptTemplate.from_messages([("system", _SYSTEM), ("human", _HUMAN)])
        chain = prompt | (self._model or structured_model(VideoPromptPack))

        creative = idea.get("creative") or {}
        creative_parts = []
        if creative.get("titles"):
            creative_parts.append(
                "Titles: " + "; ".join(t.get("title", "") for t in creative["titles"][:3])
            )
        if creative.get("description"):
            creative_parts.append("Description: " + str(creative["description"])[:600])
        if creative.get("thumbnail_concepts"):
            creative_parts.append("Thumbnails: " + "; ".join(creative["thumbnail_concepts"][:3]))
        if creative.get("video_plan"):
            creative_parts.append("Existing scene notes: " + "; ".join(creative["video_plan"][:8]))

        brief_parts = []
        if brief_body:
            if brief_body.get("objective"):
                brief_parts.append("Objective: " + str(brief_body["objective"]))
            if brief_body.get("outline"):
                brief_parts.append(
                    "Outline: "
                    + "; ".join(
                        f"{s.get('heading', '')}: {s.get('notes', '')}"
                        for s in brief_body["outline"][:8]
                    )
                )
            if brief_body.get("shot_list"):
                brief_parts.append("Shot list: " + "; ".join(brief_body["shot_list"][:10]))
            if brief_body.get("editor_notes"):
                brief_parts.append("Notes: " + str(brief_body["editor_notes"])[:400])

        return chain.invoke(
            {
                "context": context,
                "title": idea.get("title", ""),
                "hook": idea.get("hook", ""),
                "format": idea.get("format", "video"),
                "keywords": ", ".join(idea.get("keywords") or []),
                "creative": "\n".join(creative_parts) or "none yet",
                "brief": "\n".join(brief_parts) or "none yet",
                "aspect_ratio": aspect_ratio,
                "duration_seconds": duration_seconds,
            }
        )
