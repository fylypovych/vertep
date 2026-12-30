#!/usr/bin/env python3
"""Component releases and change-impact CI (#510).

  impact   --base REF --head REF | --files a b c   -> JSON: component impact and CI job groups
  select   --head REF --releases F                -> JSON: unpublished component changes and errors
  plan     --components a,b --sha SHA [--releases F] -> JSON: tag per component, collision checks,
                                                       image to build, backfill of packageless releases
  history                                           -> JSON: shared release -> first independent version
  manifest --component X --sha SHA --private-key K --public-key P --output F [--artifact name=path ...] [--image digest]
  package  --component X --private-key K --output F [--image ref@sha256:...] [--key-id ID] [--revision SHA]
           [--extra-image service=ref@sha256:...]
                                                    -> signed module package (package.json + .sha256)
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import components as c  # noqa: E402


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def _tags() -> dict[str, str]:
    """tag -> commit, from the local repository (the workflow fetches all tags first)."""
    result = {}
    for line in _git("for-each-ref", "--format=%(refname:strip=2) %(objectname) %(*objectname)", "refs/tags").splitlines():
        fields = line.split()
        name, object_sha = fields[:2]
        result[name] = fields[2] if len(fields) == 3 else object_sha
    return result


def ci_job_groups(full_suite: bool, components: list[str], reasons: dict[str, list[str]]) -> dict[str, bool]:
    # Unknown paths, CORE changes and shared contracts retain all integration coverage.
    shared = full_suite or "shared_contract" in reasons
    names = set(components)
    deployment_files = (
        path for component in names - {"lab"}
        for path in reasons.get(f"component:{component}", [])
    )
    # Component categories for conditional CI execution
    gpu_components = {"lab", "text", "image", "audio"}
    database_components = {"backup", "publisher", "storyboard", "monitoring", "lab"}
    infrastructure_components = {"monitoring", "core"}
    return {
        "moneyprinter": shared or bool(names & {"text", "image", "audio"}),
        "bootstrap": shared or any(Path(path).name in {"manifest.yaml", "Dockerfile"}
                                   for path in deployment_files),
        "media": shared or bool(names & {"text", "image", "audio", "publisher", "brands",
                                        "characters", "storyboard"}),
        "core": shared or "core" in names,
        "gpu": shared or bool(names & gpu_components),
        "database": shared or bool(names & database_components),
        "infrastructure": shared or bool(names & infrastructure_components),
        "web-ui": shared or "web-ui" in names,
    }


def cmd_impact(args) -> dict:
    if args.files is not None:
        changed = args.files
    else:
        error = None
        if not args.base or set(args.base) == {"0"}:
            error = "no base commit"
        else:
            try:
                # Count the deleted and added paths of a rename independently.
                changed = _git("diff", "--no-renames", "--name-only", args.base, args.head).splitlines()
            except subprocess.CalledProcessError:
                error = "base not available"
        if error:
            reasons = {"unknown": [error]}
            return {"full_suite": True, "components": [], "tests": [], "reasons": reasons,
                    "changed_count": 0, "ignored": [], "release_components": [], "deployment_lifecycle": True,
                    "ci": ci_job_groups(True, [], reasons)}
    normalized = sorted({n for p in changed if p.strip() and (n := c.normalize_changed_path(p))})
    result = c.impact(normalized)
    return {**result.to_dict(), "changed_count": len(normalized), "ignored": result.ignored,
            "release_components": result.release_components,
            "ci": ci_job_groups(result.full_suite, result.components, result.reasons)}


def cmd_select_releases(args) -> dict:
    """Compare each official component with its last published stable Git tag."""
    registry = c.load_registry()
    tags = _tags()
    metadata = json.loads(Path(args.releases).read_text(encoding="utf-8"))
    if not isinstance(metadata, list):
        raise c.ComponentError("Expected a complete list of GitHub release metadata")
    published = {
        row["tag"]: row for row in metadata
        if row.get("draft") is False and row.get("prerelease") is False
    }
    head = _git("rev-parse", "--verify", f"{args.head}^{{commit}}").strip()
    selected, errors, bases = [], {}, {}
    changed_by_base: dict[str, set[str]] = {}
    for component, spec in sorted(registry["components"].items()):
        if spec["kind"] != "module":
            continue
        previous = c.component_versions(component, list(published))
        baseline = previous[-1] if previous else None
        version = c.declared_version(component, ROOT, registry)
        tag = c.tag_name(component, version)
        if baseline:
            baseline_tag = c.tag_name(component, baseline)
            bases[component] = baseline_tag
            base_sha = tags.get(baseline_tag)
            if not base_sha:
                errors[component] = f"Опублікований тег {baseline_tag} відсутній у Git; випуск зупинено."
                continue
            if base_sha not in changed_by_base:
                paths = _git("diff", "--no-renames", "--name-only", base_sha, head).splitlines()
                changed_by_base[base_sha] = set(c.impact(paths, registry).release_components)
            if component not in changed_by_base[base_sha]:
                # A partially published package can be repaired only on its exact tagged SHA.
                assets = set(published[baseline_tag].get("assets", []))
                expected = {f"{tag}.manifest.json", "package.json", "package.json.sha256"}
                if not (spec.get("image") and tag == baseline_tag and base_sha == head and expected - assets):
                    continue
            elif c.parse_version(version) <= c.parse_version(baseline):
                errors[component] = (
                    f"Файли {component} змінилися від {baseline_tag}, але версія {version} "
                    f"не новіша за {baseline}. Підніміть версію в {spec['version_source']}."
                )
                continue
        try:
            # Include every tag in the guard, even if a draft or unpublished tag does
            # not qualify as a baseline for deciding what changed.
            c.check_release(component, version, head, tags)
        except c.ComponentError as error:
            errors[component] = str(error)
            continue
        selected.append(component)
    return {"release_components": selected, "published_bases": bases, "errors": errors}


def cmd_plan(args) -> dict:
    registry = c.load_registry()
    tags = _tags()
    releases = {}
    if args.releases:
        releases = {item["tag"]: item for item in json.loads(Path(args.releases).read_text())}
    plan = {}
    for component in [item for item in args.components.split(",") if item]:
        spec = registry["components"][component]
        version = c.declared_version(component, ROOT, registry)
        tag = c.tag_name(component, version)
        owner = tags.get(tag)
        release = releases.get(tag)
        expected_assets = {f"{tag}.manifest.json", "package.json", "package.json.sha256"}
        missing_assets = expected_assets.difference((release or {}).get("assets") or [])
        entry = {"version": version, "kind": spec["kind"], "tag": tag, "publish": False, "backfill": False}
        for field in ("image", "extra_images"):
            if spec.get(field):
                entry[field] = spec[field]
        try:
            c.check_release(component, version, args.sha, tags)
            if spec["kind"] == "module":
                if release and not release.get("draft"):
                    if owner != args.sha:
                        raise c.ComponentError(f"Published release {tag} has no verified matching tag")
                    entry["backfill"] = bool(spec.get("image") and missing_assets)
                else:
                    if release and release.get("target") != args.sha and not (owner == args.sha and release.get("target") in {None, "main"}):
                        raise c.ComponentError(f"Draft release {tag} does not target {args.sha}")
                    entry["publish"] = True
        except c.ComponentError as error:
            entry["error"] = str(error)
            # A different-SHA *published* release with unchanged component content is
            # not a new release. Preserve the historical package backfill only there.
            if owner and owner != args.sha and (not release or not release.get("draft")):
                changed = _git("diff", "--name-only", owner, args.sha).splitlines()
                if not any(fnmatch.fnmatch(path, pattern) for path in changed for pattern in spec["paths"]):
                    entry.pop("error", None)
                    if release and spec["kind"] == "module" and spec.get("image") and missing_assets:
                        entry.update(backfill=True, commit=owner)
        plan[component] = entry
    return plan


def cmd_history(_args) -> dict:
    log = []
    raw = _git("log", "--reverse", "--format=@@%H%x09%s", "--name-only")
    for block in raw.split("@@")[1:]:
        head, *files = block.strip().splitlines()
        sha, subject = head.split("\t", 1)
        log.append((sha, subject, [f for f in files if f]))
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    releases = c.shared_releases(log, changelog)
    return {"shared_releases": len(releases), "last_shared": releases[-1][0] if releases else None,
            "modules": c.history_mapping(releases, list(_tags()))}


def cmd_manifest(args) -> dict:
    import yaml
    registry = c.load_registry()
    spec = registry["components"][args.component]
    version = c.declared_version(args.component, ROOT, registry)
    artifacts = []
    for item in args.artifact or []:
        name, path = item.split("=", 1)
        data = Path(path).read_bytes()
        artifacts.append({"name": name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
    for digest in args.image or []:
        artifacts.append({"name": "image", "digest": digest})
    # The released package's manifest carries compatibility and API (#510), as in cmd_package.
    source = spec.get("package_manifest") or spec["version_source"]
    if spec["kind"] != "module":
        manifest = {}
    elif Path(source).name == "VERSION":
        # A module whose manifest is generated by its own builder (Character Engine): read the built package.
        package = dict(item.split("=", 1) for item in args.artifact or []).get("package.json")
        if not package:
            raise SystemExit(f"{args.component}: the manifest needs --artifact package.json=PATH")
        manifest = json.loads(Path(package).read_text(encoding="utf-8"))["manifest"]
    else:
        manifest = yaml.safe_load((ROOT / source).read_text(encoding="utf-8"))
    module = manifest.get("module") if isinstance(manifest.get("module"), dict) else manifest
    compatibility = {"core": module.get("core_compatibility")
                     or {"min": module.get("min_core_version"), "max": module.get("max_core_version") or None},
                     "api": module.get("api") and {"namespace": module["api"].get("namespace"),
                                                   "version": module["api"].get("version")}}
    dependencies = [{"component": item} if isinstance(item, str) else item
                    for item in (module.get("dependencies") or [])]
    document = c.build_manifest(args.component, version, args.sha, artifacts,
                                compatibility=compatibility, dependencies=dependencies, registry=registry)
    signed = c.sign_manifest(document, Path(args.private_key).read_bytes())
    # The signature must verify with the published key, before anything is published.
    c.verify_manifest(signed, Path(args.public_key).read_bytes(), registry=registry)
    Path(args.output).write_text(json.dumps(signed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"written": args.output, "tag": signed["tag"]}


def cmd_package(args) -> dict:
    key_id = args.key_id
    trust = json.loads(c.PUBLISHER_TRUST.read_text(encoding="utf-8")) if c.PUBLISHER_TRUST.exists() else {}
    keys = (trust.get("vertep") or {}).get("keys") or {}
    if key_id is None:
        if not keys:
            raise SystemExit("config/module-trust/publishers.json has no vertep key: run scripts/create-module-signing-key.py")
        key_id = list(keys)[-1]
    extra = dict(item.split("=", 1) for item in args.extra_image or [])
    builder = (c.load_registry()["components"][args.component].get("image") or {}).get("builder")
    if builder == "character_engine":
        # Its package carries the exact migrations, UI and image it was built from (bundle_source).
        from modules.character_engine.packaging import release_input
        if not args.image or not args.revision:
            raise SystemExit("character_engine needs --image and --revision")
        unsigned = release_input.unsigned_package(args.image, args.revision)
    else:
        unsigned = c.build_package(args.component, image=args.image, extra_images=extra)
    package = c.sign_package(unsigned, Path(args.private_key).read_bytes(), key_id)
    if key_id in keys:
        # The signature must verify with the public key CORE trusts, before anything is published.
        from core.module.packages import verify_package
        from core.module.trust import TrustStore
        verify_package(package, TrustStore.from_root(c.PUBLISHER_TRUST.parent))
    data = (json.dumps(package, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    Path(args.output).write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    Path(args.output + ".sha256").write_text(f"{digest}  package.json\n", encoding="utf-8")
    return {"written": args.output, "sha256": digest, "signer": key_id, "image": args.image}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    impact = sub.add_parser("impact")
    impact.add_argument("--base")
    impact.add_argument("--head", default="HEAD")
    impact.add_argument("--files", nargs="*")
    select = sub.add_parser("select")
    select.add_argument("--head", default="HEAD")
    select.add_argument("--releases", required=True)
    plan = sub.add_parser("plan")
    plan.add_argument("--components", required=True)
    plan.add_argument("--sha", required=True)
    plan.add_argument("--releases")
    plan.add_argument("--check", action="store_true", help="exit nonzero if any affected component has a conflict")
    sub.add_parser("history")
    manifest = sub.add_parser("manifest")
    manifest.add_argument("--component", required=True)
    manifest.add_argument("--sha", required=True)
    manifest.add_argument("--private-key", required=True)
    manifest.add_argument("--public-key", required=True)
    manifest.add_argument("--output", required=True)
    manifest.add_argument("--artifact", action="append")
    manifest.add_argument("--image", action="append")
    package = sub.add_parser("package")
    package.add_argument("--component", required=True)
    package.add_argument("--private-key", required=True)
    package.add_argument("--output", required=True)
    package.add_argument("--image")
    package.add_argument("--key-id")
    package.add_argument("--revision", help="source commit recorded in a builder-made package")
    package.add_argument("--extra-image", action="append", help="service=ref@sha256:... (LAB lab-web)")
    args = parser.parse_args()
    handler = {"impact": cmd_impact, "select": cmd_select_releases, "plan": cmd_plan, "history": cmd_history, "manifest": cmd_manifest,
               "package": cmd_package}[args.command]
    result = handler(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "plan" and args.check and any("error" in entry for entry in result.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
