import logging
import os
import time
import json
from pathlib import Path
import httpx

logger = logging.getLogger(__name__)

REFERENCE_PLACEHOLDER = "REFERENCE_IMAGE"
TEXT_PLACEHOLDERS = frozenset({
    "TOPIC",
    "CHECKPOINT",
    "SEED",
    "WIDTH",
    "HEIGHT",
    "IPADAPTER_MODEL",
    "CLIP_VISION_MODEL",
    "WAN_UNET_MODEL",
    "WAN_14B_MODEL",
    "WAN_14B_LOW_NOISE_MODEL",
    "WAN_CLIP_MODEL",
    "WAN_VAE_MODEL",
    "WAN_14B_VAE_MODEL",
    "LTX_MODEL",
    "LTX_TEXT_ENCODER",
    "LTX_DISTILLED_LORA",
    "LORA_MODEL",
})
SUPPORTED_PLACEHOLDERS = TEXT_PLACEHOLDERS | {REFERENCE_PLACEHOLDER}


def placeholder_values(topic: str) -> dict[str, str]:
    """Runtime substitution mapping for ComfyUI workflow string placeholders."""
    return {
        "TOPIC": topic,
        "CHECKPOINT": os.getenv("COMFYUI_CHECKPOINT", "model.safetensors"),
        "SEED": os.getenv("COMFYUI_SEED", "42"),
        "WIDTH": os.getenv("COMFYUI_WIDTH", "768"),
        "HEIGHT": os.getenv("COMFYUI_HEIGHT", "432"),
        "IPADAPTER_MODEL": os.getenv("COMFYUI_IPADAPTER_MODEL", "ip-adapter-plus_sdxl_vit-h.safetensors"),
        "CLIP_VISION_MODEL": os.getenv("COMFYUI_CLIP_VISION_MODEL", "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors"),
        "WAN_UNET_MODEL": os.getenv("COMFYUI_WAN_UNET_MODEL", "wan2.2_ti2v_5B_fp16.safetensors"),
        "WAN_14B_MODEL": os.getenv("COMFYUI_WAN_14B_MODEL", "wan2.2_t2v_high_noise_14B_fp8_scaled.safetensors"),
        "WAN_14B_LOW_NOISE_MODEL": os.getenv(
            "COMFYUI_WAN_14B_LOW_NOISE_MODEL", "wan2.2_t2v_low_noise_14B_fp8_scaled.safetensors"
        ),
        "WAN_CLIP_MODEL": os.getenv("COMFYUI_WAN_CLIP_MODEL", "umt5_xxl_fp8_e4m3fn_scaled.safetensors"),
        "WAN_VAE_MODEL": os.getenv("COMFYUI_WAN_VAE_MODEL", "wan2.2_vae.safetensors"),
        "WAN_14B_VAE_MODEL": os.getenv("COMFYUI_WAN_14B_VAE_MODEL", "wan_2.1_vae.safetensors"),
        "LTX_MODEL": os.getenv("COMFYUI_LTX_MODEL", "ltx-2.3-22b-dev-fp8.safetensors"),
        "LTX_TEXT_ENCODER": os.getenv("COMFYUI_LTX_TEXT_ENCODER", "gemma_3_12B_it_fp4_mixed.safetensors"),
        "LTX_DISTILLED_LORA": os.getenv("COMFYUI_LTX_DISTILLED_LORA", "ltx-2.3-22b-distilled-lora-384.safetensors"),
        "LORA_MODEL": os.getenv("COMFYUI_LORA_MODEL", ""),
    }

def _substitute_placeholders(obj, mapping: dict[str, str]):
    """Recursively replace ``{{TOKEN}}`` placeholders inside a workflow structure.

    This operates on the parsed workflow (dict/list) rather than on its JSON
    serialization, so any ``topic`` value (newlines, backslashes, quotes,
    Unicode) is carried verbatim without risking a ``JSONDecodeError`` or an
    unterminated string before the prompt is submitted.
    """
    if isinstance(obj, dict):
        return {key: _substitute_placeholders(value, mapping) for key, value in obj.items()}
    if isinstance(obj, list):
        return [_substitute_placeholders(item, mapping) for item in obj]
    if isinstance(obj, str):
        for token, replacement in mapping.items():
            obj = obj.replace(f"{{{{{token}}}}}", replacement)
        return obj
    return obj


class PromptCancelledError(RuntimeError):
    """Raised when a prompt was cancelled and its (late) result must be discarded."""


def apply_references(workflow: dict, names: list[str]) -> dict:
    """Point the workflow's reference input at the uploaded images.

    The input is a LoadImage node holding ``{{REFERENCE_IMAGE}}``. Further images are added
    through ImageBatch. A workflow without that input fails: silently ignoring the
    references would render a different character.
    """
    ref_token = f"{{{{{REFERENCE_PLACEHOLDER}}}}}"
    node_id = next((key for key, node in workflow.items()
                    if node.get("inputs", {}).get("image") == ref_token), None)
    if node_id is None:
        raise RuntimeError(f"Workflow has no {ref_token} input for the character references")
    workflow[node_id]["inputs"]["image"] = names[0]
    output = node_id
    for index, name in enumerate(names[1:], 1):
        load, batch = f"ref_load_{index}", f"ref_batch_{index}"
        workflow[load] = {"class_type": "LoadImage", "inputs": {"image": name}}
        workflow[batch] = {"class_type": "ImageBatch",
                           "inputs": {"image1": [output, 0], "image2": [load, 0]}}
        output = batch
    if output != node_id:
        for key, node in workflow.items():
            if key.startswith(("ref_load_", "ref_batch_")):
                continue
            for field, value in node.get("inputs", {}).items():
                if value == [node_id, 0]:
                    node["inputs"][field] = [output, 0]
    return workflow


def queue_prompt_ids(state: dict) -> tuple[set[str], set[str]]:
    """Parse complete queue evidence; a malformed row can hide active work."""
    groups = []
    for name in ("queue_running", "queue_pending"):
        entries = state[name]
        if not isinstance(entries, list):
            raise ValueError(f"Invalid ComfyUI {name} list")
        ids = set()
        for entry in entries:
            if not isinstance(entry, (list, tuple)) or len(entry) < 2 or not isinstance(entry[1], str):
                raise ValueError(f"Invalid ComfyUI {name} entry")
            ids.add(entry[1])
        groups.append(ids)
    return groups[0], groups[1]


# SDXL at 25 steps needs about 9 minutes on a 6 GB GPU, a video scene even more.
GENERATION_TIMEOUT_SECONDS = 1800
SELF_TEST_TIMEOUT_SECONDS = 300


class ComfyUIAdapter:
    def __init__(self) -> None:
        self.current_prompt_id: str | None = None
        # Prompts we could not remove from the ComfyUI queue.  ComfyUI only allows
        # deleting a *pending* prompt; an executing one cannot be stopped without a
        # global ``/interrupt`` that would also abort unrelated work.  Such prompts
        # are therefore abandoned locally: their late result is rejected instead of
        # being reported as a success.
        self._abandoned_prompts: set[str] = set()

    def missing_checkpoint(self, name: str) -> bool:
        """True when ComfyUI lists its checkpoints and ``name`` is not among them."""
        if os.getenv("DEMO_MODE", "false").lower() == "true":
            return False
        response = httpx.get(f"{os.getenv('COMFYUI_URL', 'http://localhost:8188')}/object_info/CheckpointLoaderSimple",
                             timeout=15)
        response.raise_for_status()
        return name not in response.json()["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]

    def submit(self, workflow: dict) -> dict:
        if os.getenv("DEMO_MODE", "false").lower() == "true":
            return {"prompt_id": "demo", "status": "STUB"}
        response = httpx.post(f"{os.getenv('COMFYUI_URL', 'http://localhost:8188')}/prompt",
                              json={"prompt": workflow}, timeout=30)
        response.raise_for_status()
        return response.json()

    def wait_for_result(self, prompt_id: str, timeout: int = GENERATION_TIMEOUT_SECONDS) -> dict:
        if os.getenv("DEMO_MODE", "false").lower() == "true":
            return {"prompt_id": prompt_id, "status": "STUB"}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if prompt_id in self._abandoned_prompts:
                raise PromptCancelledError(f"ComfyUI prompt was cancelled: {prompt_id}")
            try:
                response = httpx.get(f"{os.getenv('COMFYUI_URL', 'http://localhost:8188')}/history/{prompt_id}", timeout=10)
            except httpx.ReadTimeout:
                continue  # ComfyUI does not answer while it loads a model; the deadline still applies
            response.raise_for_status()
            history = response.json()
            # A result that arrives after the cancellation was requested is stale by
            # definition: it must never be turned into an artifact.
            if prompt_id in self._abandoned_prompts:
                raise PromptCancelledError(f"ComfyUI prompt was cancelled: {prompt_id}")
            if prompt_id in history:
                return history[prompt_id]
            time.sleep(2)
        self._stop_prompt(prompt_id)
        raise TimeoutError(f"ComfyUI prompt timed out: {prompt_id}")

    def _stop_prompt(self, prompt_id: str) -> None:
        """Free the GPU from our own overdue prompt; ComfyUI matches the id, so other work is safe."""
        try:
            httpx.post(f"{os.getenv('COMFYUI_URL', 'http://localhost:8188')}/api/jobs/{prompt_id}/cancel",
                       timeout=10).raise_for_status()
        except httpx.HTTPError as error:
            logger.warning("ComfyUI did not stop overdue prompt %s: %s", prompt_id, error)

    def generate(self, workflow_path: str, topic: str) -> tuple[bytes, str]:
        data, filename, kind = self.generate_output(workflow_path, topic, "image")
        if kind != "image":
            raise RuntimeError("ComfyUI workflow did not return an image")
        return data, filename

    def _upload_reference(self, name: str, data: bytes) -> str:
        response = httpx.post(f"{os.getenv('COMFYUI_URL', 'http://localhost:8188')}/upload/image",
                              files={"image": (name, data)}, data={"overwrite": "true"}, timeout=60)
        response.raise_for_status()
        return response.json()["name"]

    def generate_self_test(self, workflow_path: str) -> tuple[bytes, str, str]:
        return self.generate_output(workflow_path, "Vertep worker self-test", "image", self_test=True)

    def generate_output(self, workflow_path: str, topic: str, task_type: str = "image",
                        references: list[tuple[str, bytes]] | None = None, *,
                        self_test: bool = False) -> tuple[bytes, str, str]:
        if os.getenv("DEMO_MODE", "false").lower() == "true":
            if task_type != "image":
                raise RuntimeError("Demo mode has no synthetic video workflow")
            width, height = 640, 360
            return (f"P6\n{width} {height}\n255\n".encode() + bytes((34, 54, 48)) * width * height,
                    "scene-001.ppm", "image")
        workflow_root = Path(os.getenv("WORKFLOWS_ROOT", "workflows")).resolve()
        p = Path(workflow_path)
        if p.is_absolute():
            path = p.resolve()
        elif p.parts and p.parts[0] == "workflows":
            # ``workflows/<name>`` is the repository-relative convention; it is always
            # resolved inside WORKFLOWS_ROOT so a node cannot silently read a
            # different, non-persistent copy of the same workflow.
            path = (workflow_root / Path(*p.parts[1:])).resolve()
        else:
            path = (workflow_root / p).resolve()
        if path != workflow_root and workflow_root not in path.parents and not (workflow_root.name == "workflows" and workflow_root.parent in path.parents):
            raise ValueError("Workflow path escapes WORKFLOWS_ROOT")
        if not path.exists():
            raise FileNotFoundError(f"ComfyUI workflow not found: {workflow_path}")
        workflow = json.loads(path.read_text(encoding="utf-8"))
        sidecar = path.with_name(path.name + ".meta.json")
        if sidecar.exists():
            from core.comfyui_model_downloads import require_models
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            require_models(meta.get("required_models", []))
        # API workflows may use SUPPORTED_PLACEHOLDERS in string inputs. Substitute
        # inside the workflow structure so that arbitrary ``topic`` values
        # (newlines, backslashes, quotes, Unicode) cannot corrupt serialized JSON.
        workflow = _substitute_placeholders(workflow, placeholder_values(topic))
        if self_test:
            # Reduce only the built-in readiness probe, not production workflows.
            # The pinned workflow file itself remains unchanged on existing nodes.
            for node in workflow.values():
                if node.get("class_type") == "KSampler":
                    node["inputs"]["steps"] = 2
                elif node.get("class_type") == "EmptyLatentImage":
                    node["inputs"].update(width=512, height=512)
        if references:
            workflow = apply_references(
                workflow, [self._upload_reference(name, data) for name, data in references])
        elif any(isinstance(node, dict) and node.get("inputs", {}).get("image") == "{{REFERENCE_IMAGE}}"
                 for node in workflow.values()):
            raise ValueError("Workflow requires an input image")
        submitted = self.submit(workflow)
        prompt_id = submitted.get("prompt_id")
        if not prompt_id:
            raise RuntimeError("ComfyUI returned no prompt_id")
        self.current_prompt_id = prompt_id
        try:
            result = self.wait_for_result(
                prompt_id, SELF_TEST_TIMEOUT_SECONDS if self_test else GENERATION_TIMEOUT_SECONDS)
        finally:
            self.current_prompt_id = None
            if prompt_id not in self._abandoned_prompts:
                self._abandoned_prompts.discard(prompt_id)
        output_keys = ("images",) if task_type == "image" else ("videos", "gifs")
        for node in result.get("outputs", {}).values():
            for output_key in output_keys:
                for artifact in node.get(output_key, []):
                    response = httpx.get(f"{os.getenv('COMFYUI_URL', 'http://localhost:8188')}/view",
                                         params={"filename": artifact["filename"], "subfolder": artifact.get("subfolder", ""),
                                                 "type": artifact.get("type", "output")}, timeout=120)
                    response.raise_for_status()
                    return response.content, Path(artifact["filename"]).name, task_type
        raise RuntimeError(f"ComfyUI completed without a {task_type} output")

    def cancelled_work_finished(self) -> bool:
        """Check that the abandoned prompt(s) left the real backend queue.

        No global interrupt: the next Worker lease must wait until our own
        running prompt drains. A failed/malformed queue probe is not evidence
        of completion.
        """
        if not self._abandoned_prompts:
            return True
        try:
            response = httpx.get(
                f"{os.getenv('COMFYUI_URL', 'http://localhost:8188').rstrip('/')}/queue", timeout=10)
            response.raise_for_status()
            running, pending = queue_prompt_ids(response.json())
            self._abandoned_prompts.intersection_update(running | pending)
            return not self._abandoned_prompts
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            return False

    def cancel(self) -> bool:
        """Cancel *only* this adapter's prompt.

        Only queued work may be removed on a shared ComfyUI. Running work is
        abandoned locally: its late result is refused. Never interrupt another
        prompt or request a global interrupt.
        """
        if os.getenv("DEMO_MODE", "false").lower() == "true":
            self.current_prompt_id = None
            return True
        prompt_id = self.current_prompt_id
        if not prompt_id:
            # Nothing of ours is running: never fall back to a global action.
            return True
        self.current_prompt_id = None
        self._abandoned_prompts.add(prompt_id)
        url = f"{os.getenv('COMFYUI_URL', 'http://localhost:8188')}/queue"

        def queue_ids():
            response = httpx.get(url, timeout=10)
            response.raise_for_status()
            return queue_prompt_ids(response.json())

        try:
            running, pending = queue_ids()
            if prompt_id in running or prompt_id not in pending:
                return False
            response = httpx.post(url, json={"delete": [prompt_id]}, timeout=10)
            response.raise_for_status()
            # Upstream returns 200 even for a no-op, including if execution
            # started between the read and the deletion.
            running, pending = queue_ids()
            return prompt_id not in running and prompt_id not in pending
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            return False
