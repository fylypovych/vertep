"""Model downloads from the installed template manifest, not user-supplied URLs."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

MODEL_DIRECTORIES = frozenset({
    "checkpoints", "diffusion_models", "unet", "vae", "text_encoders", "clip",
    "clip_vision", "loras", "controlnet", "upscale_models", "embeddings",
    "model_patches", "hypernetworks", "style_models", "ipadapter",
    "latent_upscale_models", "audio_encoders",
})
MODEL_EXTENSIONS = {".safetensors", ".gguf", ".onnx"}
FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,239}$")
HOSTS = {"huggingface.co", "modelscope.cn", "www.modelscope.cn"}
CDN_DOMAINS = (".huggingface.co", ".hf.co")  # Hugging Face redirects files to changing hosts of these domains
MAX_REDIRECTS = 6


def model_root():
    return Path(os.getenv("VERTEP_COMFYUI_MODELS_ROOT", "/vertep_share/ai/models/comfyui"))


def _validate_url(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not (host in HOSTS or host.endswith(CDN_DOMAINS)) or parsed.username or parsed.password or parsed.port not in (443, None):
        raise ValueError("Адреса моделі не входить до дозволених джерел")
    if parsed.hostname == "huggingface.co" and "/resolve/" not in parsed.path:
        raise ValueError("Посилання не веде на файл Hugging Face")
    return url


def model_path(entry, root=None):
    if entry.get("directory") not in MODEL_DIRECTORIES:
        raise ValueError(f"Непідтримувана тека моделі: {entry.get('directory')}")
    name = entry.get("name", "")
    if not FILE_NAME.fullmatch(name) or Path(name).suffix.lower() not in MODEL_EXTENSIONS:
        raise ValueError(f"Непідтримувана назва файлу моделі: {name}")
    root = Path(root or model_root()).resolve()
    target = root / entry["directory"] / name
    # Refuse symlink substitution even within the managed model store.
    if target.is_symlink() or target.parent.is_symlink() or root not in target.resolve().parents:
        raise ValueError("Небезпечний шлях для моделі")
    return target


def _check_file(path, entry):
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    if entry.get("size") is not None and path.stat().st_size != int(entry["size"]):
        return False
    if entry.get("sha256"):
        with path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest().lower() != str(entry["sha256"]).lower():
                return False
    return True


def model_status(entries, root=None):
    root = Path(root or model_root())
    files, missing_bytes = [], 0
    unknown = False
    for entry in entries:
        target = model_path(entry, root)
        size = entry.get("size")
        if size is not None and (isinstance(size, bool) or int(size) <= 0):
            raise ValueError("Invalid model size")
        _validate_url(entry["url"])
        state = "ready" if _check_file(target, entry) else "conflict" if target.exists() else "missing"
        if state != "ready":
            if size is None:
                unknown = True
            else:
                missing_bytes += int(size)
        files.append({**entry, "state": state})
    probe = root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return {"files": files, "missing_bytes": None if unknown else missing_bytes,
            "free_bytes": shutil.disk_usage(probe).free}


def require_models(entries, root=None):
    # Old built-in metadata uses string placeholders, validated separately by
    # the existing ComfyUI loader. New manifests always describe actual files.
    absent = [str(file["directory"]) + "/" + str(file["name"])
              for file in entries if isinstance(file, dict) and not _check_file(model_path(file, root), file)]
    if absent:
        raise RuntimeError("Немає файлів моделей або вони неповні: " + ", ".join(absent))


def _response(client, method, url):
    """Validate every redirect, including signed CDN targets; no credentials."""
    for _ in range(MAX_REDIRECTS + 1):
        request = client.build_request(method, _validate_url(url))
        response = client.send(request, stream=True, follow_redirects=False)
        if response.status_code in {301, 302, 303, 307, 308}:
            location = response.headers.get("location")
            response.close()
            if not location:
                raise ValueError("Model redirect has no target")
            url = urljoin(url, location)
            continue
        if response.status_code in {401, 403}:
            response.close()
            raise ValueError("Модель потребує входу або прийняття ліцензії на Hugging Face")
        try:
            response.raise_for_status()
        except BaseException:
            response.close()
            raise
        return response
    raise ValueError("Забагато переадресацій під час завантаження моделі")


def resolve_sizes(entries):
    sizes = []
    with httpx.Client(timeout=20, trust_env=False) as client:
        for entry in entries:
            entry = dict(entry)
            if entry.get("size") is None:
                try:
                    response = _response(client, "HEAD", entry["url"])
                    try:
                        length = response.headers.get("content-length")
                        if length and int(length) > 0:
                            entry["size"] = int(length)
                    finally:
                        response.close()
                except ValueError as error:
                    entry["access_error"] = str(error)
                except httpx.HTTPError:
                    entry["access_error"] = "Джерело недоступне, розмір файлу невідомий"
            sizes.append(entry)
    return sizes


def download_model(entry, *, root=None, stop=None, progress=lambda count: None, client=None):
    target = model_path(entry, root)
    _validate_url(entry["url"])
    if _check_file(target, entry):
        return
    if target.exists():
        raise ValueError(f"Файл {entry['name']} уже є, але неповний; він не буде перезаписаний")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name("." + target.name + "." + uuid.uuid4().hex + ".partial")
    owned_client = client is None
    if owned_client:
        client = httpx.Client(timeout=httpx.Timeout(30, read=120), trust_env=False)
    try:
        response = _response(client, "GET", entry["url"])
        try:
            expected = int(entry.get("size") or response.headers.get("content-length") or 0)
            if expected <= 0:
                raise ValueError("Розмір моделі невідомий")
            if shutil.disk_usage(target.parent).free < expected:
                raise ValueError("Недостатньо місця на диску для моделі")
            checksum = hashlib.sha256()
            count = 0
            with partial.open("xb") as file:
                for chunk in response.iter_raw():
                    if stop is not None and stop.is_set():
                        raise InterruptedError("Завантаження скасовано")
                    count += len(chunk)
                    if count > expected:
                        raise ValueError("Завантажений файл більший за очікуваний")
                    file.write(chunk)
                    checksum.update(chunk)
                    progress(len(chunk))
                file.flush()
                os.fsync(file.fileno())
            if count != expected:
                raise ValueError("Модель завантажено не повністю")
            if entry.get("sha256") and checksum.hexdigest().lower() != str(entry["sha256"]).lower():
                raise ValueError("Контрольна сума моделі не збігається")
            if stop is not None and stop.is_set():
                raise InterruptedError("Завантаження скасовано")
            # Atomic publication without replacing a pre-existing filename.
            try:
                os.link(partial, target)
            except FileExistsError:
                if not _check_file(target, entry):
                    raise ValueError("Інший процес уже створив файл із цією назвою")
        finally:
            response.close()
    finally:
        partial.unlink(missing_ok=True)
        if owned_client:
            client.close()


class ModelDownload:
    def __init__(self, entries):
        self.entries = entries
        self.stop = threading.Event()
        self.status = "queued"
        self.downloaded_bytes = 0
        self.error = None
        self.lock = threading.Lock()

    def cancel(self):
        self.stop.set()

    def snapshot(self):
        with self.lock:
            return {"status": self.status, "downloaded_bytes": self.downloaded_bytes, "error": self.error}

    def run(self):
        with self.lock:
            self.status = "downloading"
        try:
            readiness = model_status(self.entries)
            if any(file["state"] == "conflict" for file in readiness["files"]):
                raise ValueError("Файл моделі вже є, але неповний; він не буде перезаписаний")
            if readiness["missing_bytes"] is None:
                errors = [file.get("access_error") for file in readiness["files"] if file.get("access_error")]
                raise ValueError("; ".join(errors) or "Розмір однієї або кількох моделей невідомий")
            if readiness["free_bytes"] < readiness["missing_bytes"]:
                raise ValueError("Недостатньо місця на диску")
            def progress(count):
                with self.lock:
                    self.downloaded_bytes += count
            for file in self.entries:
                if self.stop.is_set():
                    raise InterruptedError("Завантаження скасовано")
                download_model(file, stop=self.stop, progress=progress)
            with self.lock:
                self.status = "ready"
        except Exception as error:
            with self.lock:
                self.status = "cancelled" if isinstance(error, InterruptedError) else "failed"
                # Network exceptions may carry signed redirect URLs. Never
                # expose those transient credentials in an application response.
                self.error = str(error) if isinstance(error, (ValueError, InterruptedError)) else type(error).__name__
