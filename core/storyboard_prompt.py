import json
import os

from .models import Job
from .script_agent import host_rule


PROMPT_VERSION = "1"


def build_storyboard_prompt(job: Job, character: dict, brand: dict | None = None,
                            revision: str | None = None) -> str:
    target_duration = getattr(job, "target_duration", None) or int(os.getenv("STORYBOARD_TARGET_DURATION", "60"))
    context = {
        "topic": job.topic,
        "brand": brand or {"id": job.brand_id},
        "character": character,
        "aspect_ratio": job.aspect_ratio,
        "output_preset": job.output_preset,
        "target_duration_seconds": target_duration,
        "revision_request": revision,
    }
    script = getattr(job, "script", None)
    script_rule = ""
    if script:
        # The storyboard is built from the approved script, not from the bare topic.
        context["approved_script"] = script
        script_rule = ("CONTEXT.approved_script — затверджений сценарій: побудуй розкадровку саме з нього, "
                       "збережи його сцени, порядок і текст озвучки. ")
    snap = getattr(job, "knowledge_snapshot", None)
    knowledge_block = ""
    if isinstance(snap, dict) and isinstance(snap.get("formatted_context"), str) and snap["formatted_context"].strip():
        knowledge_block = "\n" + snap["formatted_context"].strip()
    elif isinstance(character, dict) and isinstance(character.get("knowledge_context"), str) and character["knowledge_context"].strip():
        knowledge_block = "\n" + character["knowledge_context"].strip()
    return (
        "Ти створюєш розкадровку короткого українськомовного відео. "
        "Поверни лише JSON object без Markdown: title, description, hashtags та scenes. "
        "Кожна scene обов'язково містить prompt, video_prompt, voiceover, duration. "
        "duration має бути додатним числом; сумарна тривалість має бути близькою до target_duration_seconds. "
        f"{script_rule}"
        f"{host_rule((character or {}).get('name'))} "
        "Дотримуйся характеру персонажа, стилю бренду та глобальних правил безпеки.\n"
        f"CONTEXT={json.dumps(context, ensure_ascii=False)}"
        f"{knowledge_block}"
    )
