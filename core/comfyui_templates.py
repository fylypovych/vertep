"""Read installed ComfyUI templates and conservatively convert editor graphs.

Never submit a graph here: execution belongs to the Worker. Unknown or
ambiguous graph constructs are explicitly rejected rather than guessed.
"""
from __future__ import annotations

import copy
import os
import re

import httpx

TEMPLATE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,120}$")
CONTROL_VALUES = {"fixed", "increment", "decrement", "randomize"}
VIRTUAL_NODES = {"Note", "MarkdownNote"}
DYNAMIC_COMBO = "COMFY_DYNAMICCOMBO_V3"
WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO", DYNAMIC_COMBO}


def _links(graph):
    result = {}
    for link in graph.get("links", []):
        if isinstance(link, list) and len(link) >= 5:
            key, source, slot, target, target_slot = link[:5]
        elif isinstance(link, dict):
            key, source, slot, target, target_slot = (
                link[k] for k in ("id", "origin_id", "origin_slot", "target_id", "target_slot")
            )
        else:
            raise ValueError("Malformed ComfyUI link")
        if str(key) in result:
            raise ValueError("Duplicate ComfyUI link")
        result[str(key)] = (str(source), int(slot), str(target), int(target_slot))
    return result


def _option_inputs(name, spec, selected):
    """Inputs which the selected option of a dynamic combo adds: {"format.codec": ...}."""
    option = next((o for o in spec[1].get("options", []) if o.get("key") == selected), None)
    if option is None:
        raise ValueError(f"Unknown option of {name}")
    return {f"{name}.{key}": value for group in ("required", "optional")
            for key, value in option.get("inputs", {}).get(group, {}).items()}


def _missing_inputs(required, inputs):
    """An autogrow input is given as "values.a", "values.b"."""
    return {name for name in required if name not in inputs
            and not (required[name][0] == "COMFY_AUTOGROW_V3" and any(k.startswith(name + ".") for k in inputs))}


def _node_widgets(node, inputs, schema):
    values = node.get("widgets_values", [])
    if isinstance(values, dict):
        return dict(values)
    if not isinstance(values, list):
        raise ValueError("Unknown widget representation")
    by_name = {i["name"]: i for i in inputs if "name" in i}
    result = {}
    i = 0
    pending = list(schema.items())
    while pending:
        name, spec = pending.pop(0)
        spec_type = spec[0] if isinstance(spec, list) and spec else None
        opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
        entry = by_name.get(name, {})
        is_widget = ("widget" in entry or
                     (isinstance(spec_type, list) or spec_type in WIDGET_TYPES)
                     and not opts.get("forceInput") and not entry.get("link"))
        # A converted widget still has a serialized default even when linked.
        if not is_widget:
            continue
        if i >= len(values):
            if "default" in opts:
                result[name] = opts["default"]
            continue
        result[name] = values[i]
        i += 1
        if spec_type == DYNAMIC_COMBO:
            pending[:0] = _option_inputs(name, spec, result[name]).items()
        if opts.get("image_upload") and values[i:i + 1] == ["image"]:
            i += 1  # the value of the editor's upload button
        if (name in {"seed", "noise_seed"} or opts.get("control_after_generate")) and i < len(values):
            if isinstance(values[i], str) and values[i] in CONTROL_VALUES:
                i += 1
    if any(value is not None for value in values[i:]):  # None: a preview without data
        raise ValueError(f"Ambiguous widget order for {node.get('type')}")
    return result


def convert_template(graph: dict, object_info: dict) -> dict:
    """Convert editor JSON (including nested subgraphs) using installed node schemas."""
    if not isinstance(graph, dict) or not graph:
        raise ValueError("Empty template")
    if all(isinstance(node, dict) and "class_type" in node for node in graph.values()):
        prompt = copy.deepcopy(graph)
        _check_prompt(prompt, object_info)
        return prompt
    if not isinstance(graph.get("nodes"), list) or not isinstance(graph.get("links"), list):
        raise ValueError("Unknown template JSON format")
    definitions = {d["id"]: d for d in graph.get("definitions", {}).get("subgraphs", [])}
    if graph.get("extra", {}).get("groupNodes"):
        raise ValueError("Legacy group nodes are unsupported")
    prompt = {}
    unresolved = object()
    seen = 0

    def expand(doc, prefix="", incoming=None, overrides=None, ancestry=()):
        nonlocal seen
        if len(ancestry) > 12:
            raise ValueError("Nested subgraphs exceed supported depth")
        incoming, overrides = incoming or {}, overrides or {}
        links = _links(doc)
        nodes = {str(n["id"]): n for n in doc.get("nodes", [])}
        if len(nodes) != len(doc.get("nodes", [])):
            raise ValueError("Duplicate node IDs")
        seen += len(nodes)
        if seen > 4000:
            raise ValueError("Template graph is too large")
        outputs, active = {}, set()

        def linked(link_id, default=unresolved):
            try:
                source, slot, _, _ = links[str(link_id)]
            except KeyError as exc:
                raise ValueError(f"Missing link {link_id}") from exc
            if source == "-10":
                return incoming.get(slot, default)
            return output(source, slot)

        def output(node_id, output_slot):
            if node_id not in nodes:
                raise ValueError(f"Missing node {node_id}")
            node = nodes[node_id]
            kind = node.get("type")
            if kind in definitions:
                materialize(node_id)
                if output_slot not in outputs[node_id]:
                    raise ValueError("Unconnected subgraph output")
                return outputs[node_id][output_slot]
            if kind == "Reroute":
                if node_id in active:
                    raise ValueError("Cyclic reroute")
                if not node.get("inputs") or node["inputs"][0].get("link") is None:
                    raise ValueError("Unconnected reroute")
                active.add(node_id)
                value = linked(node["inputs"][0]["link"])
                active.remove(node_id)
                return value
            if kind == "PrimitiveNode":
                vals = node.get("widgets_values", [])
                if not isinstance(vals, list) or not vals:
                    raise ValueError("Unsupported primitive")
                return vals[0]
            materialize(node_id)
            if prefix + node_id not in prompt:
                raise ValueError(f"Link from unsupported/inactive node {kind}")
            return [prefix + node_id, output_slot]

        def materialize(node_id):
            if node_id in outputs:
                return
            if node_id in active:
                raise ValueError("Cyclic graph")
            active.add(node_id)
            node = nodes[node_id]
            kind = node.get("type")
            entries = node.get("inputs", [])
            if node.get("mode", 0) not in {0, 2, 4}:
                raise ValueError(f"Unsupported node mode: {kind}")
            if node.get("mode", 0) in {2, 4} or kind in VIRTUAL_NODES | {"PrimitiveNode", "Reroute"}:
                outputs[node_id] = {}
            elif kind in definitions:
                if kind in ancestry:
                    raise ValueError("Recursive subgraph")
                definition = definitions[kind]
                by_name = {v["name"]: v for v in entries}
                values = {}
                for slot, item in enumerate(definition.get("inputs", [])):
                    entry = by_name.get(item.get("name"), {})
                    if entry.get("link") is not None:
                        values[slot] = linked(entry["link"])
                proxy = node.get("properties", {}).get("proxyWidgets", [])
                saved = node.get("widgets_values") or []
                host_overrides = {}
                slots = [slot for slot, item in enumerate(definition.get("inputs", []))
                         if item.get("type") in WIDGET_TYPES]
                if saved and not proxy and isinstance(saved, list) and len(saved) == len(slots):
                    # Newer editors save one value per widget input of the subgraph, in its order.
                    for slot, value in zip(slots, saved):
                        values.setdefault(slot, value)
                elif saved:
                    if not isinstance(saved, list) or len(saved) != len(proxy):
                        raise ValueError("Ambiguous subgraph proxy widgets")
                    for pair, value in zip(proxy, saved):
                        if len(pair) != 2:
                            raise ValueError("Unknown subgraph proxy widget")
                        if pair[1] != "control_after_generate":
                            host_overrides[(str(pair[0]), pair[1])] = value
                outputs[node_id] = expand(definition, prefix + node_id + ":", values, host_overrides,
                                          ancestry + (kind,))
            else:
                spec = object_info.get(kind)
                if not isinstance(spec, dict):
                    raise ValueError(f"Node {kind} is not installed")
                if spec.get("api_node") or spec.get("is_api_node"):
                    raise ValueError(f"Paid API node {kind} is unsupported")
                input_schema = spec.get("input") or {}
                schema = {}
                for group in ("required", "optional"):
                    section = input_schema.get(group, {})
                    order = spec.get("input_order", {}).get(group, list(section))
                    schema.update({name: section[name] for name in order if name in section})
                    schema.update({name: value for name, value in section.items() if name not in schema})
                inputs = _node_widgets(node, entries, schema)
                for entry in entries:
                    name = entry.get("name")
                    if entry.get("link") is not None:
                        value = linked(entry["link"], inputs.get(name, unresolved))
                        if value is not unresolved:
                            inputs[name] = value
                for (target, key), value in overrides.items():
                    if target == node_id:
                        if key not in schema and key not in inputs:
                            raise ValueError("Unknown proxy input")
                        if schema.get(key, [None])[0] == DYNAMIC_COMBO and value != inputs.get(key):
                            raise ValueError("Unsupported override of a dynamic input")
                        inputs[key] = value
                missing = _missing_inputs(input_schema.get("required", {}), inputs)
                if missing:
                    raise ValueError(f"{kind} has unresolved inputs: {', '.join(sorted(missing))}")
                prompt[prefix + node_id] = {"class_type": kind, "inputs": inputs,
                                            "_meta": {"title": node.get("title") or kind}}
                outputs[node_id] = {}
            active.remove(node_id)

        for node_id in nodes:
            materialize(node_id)
        return {target_slot: output(source, slot) if source != "-10" else incoming.get(slot, unresolved)
                for source, slot, target, target_slot in links.values() if target == "-20"}

    expand(graph)
    _check_prompt(prompt, object_info)
    return prompt


def _check_prompt(prompt, object_info):
    if not prompt:
        raise ValueError("No executable nodes")
    for node_id, node in prompt.items():
        spec = object_info.get(node.get("class_type"))
        if not isinstance(spec, dict):
            raise ValueError(f"Node {node.get('class_type')} is not installed")
        if spec.get("api_node") or spec.get("is_api_node"):
            raise ValueError("Paid API nodes are unsupported")
        inputs = node.get("inputs", {})
        if not isinstance(inputs, dict):
            raise ValueError("Invalid API input")
        required = spec.get("input", {}).get("required", {})
        if _missing_inputs(required, inputs):
            raise ValueError(f"Unresolved API inputs at {node_id}")
        for value in inputs.values():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[1], int):
                if str(value[0]) not in prompt:
                    raise ValueError("Dangling API graph link")
    if not any(object_info[n["class_type"]].get("output_node") for n in prompt.values()):
        raise ValueError("Template has no executable output")


def template_models(graph):
    """The embedded node model manifests are authoritative, not note text."""
    seen = {}

    def walk(doc):
        for node in doc.get("nodes", []):
            for file in node.get("properties", {}).get("models", []):
                if not isinstance(file, dict) or not all(file.get(k) for k in ("name", "url", "directory")):
                    raise ValueError("Unknown model manifest")
                key = (file["directory"], file["name"])
                value = {k: file[k] for k in ("name", "url", "directory", "size", "sha256") if k in file}
                if key in seen and seen[key] != value:
                    raise ValueError("Conflicting model manifests")
                seen[key] = value
        for child in doc.get("definitions", {}).get("subgraphs", []):
            walk(child)

    walk(graph)
    return list(seen.values())


TEXT_INPUTS = ("text", "prompt")
STRING_INPUTS = {"text", "prompt", "value", "string", "string_a", "string_b"}


def _is_link(value):
    return isinstance(value, list) and len(value) == 2 and isinstance(value[1], int)


def input_candidates(prompt):
    """Scene text and input images; a text used only as a negative prompt is never offered."""
    def encoders(link, found, visited):
        """Text nodes behind a conditioning link."""
        node_id, slot = str(link[0]), link[1]
        if (node_id, slot) in visited:
            return
        visited.add((node_id, slot))
        inputs = prompt[node_id]["inputs"]
        if any(key in inputs for key in TEXT_INPUTS):
            found.add(node_id)
            return
        # Nodes that take both conditionings return them in the same order.
        both = "positive" in inputs and "negative" in inputs and slot < 2
        for key in (("positive", "negative")[slot],) if both else inputs:
            if _is_link(inputs[key]):
                encoders(inputs[key], found, visited)

    def strings(node_id, keys, found, visited):
        """Editable strings of a text node, including those that reach it by links."""
        if node_id in visited:
            return
        visited.add(node_id)
        for key, value in prompt[node_id]["inputs"].items():
            if _is_link(value) and (key in keys or keys is STRING_INPUTS):
                strings(str(value[0]), STRING_INPUTS, found, visited)
            elif key in keys and isinstance(value, str):
                found.append({"node_id": node_id, "input": key})

    positive, negative = set(), set()
    for node in prompt.values():
        for key, found in (("positive", positive), ("negative", negative)):
            if _is_link(node["inputs"].get(key)):
                encoders(node["inputs"][key], found, set())
    text = []
    visited = set()
    for node_id, node in prompt.items():
        if any(key in node["inputs"] for key in TEXT_INPUTS) and (
                node_id in positive if positive else node_id not in negative):
            strings(node_id, TEXT_INPUTS, text, visited)
    images = [{"node_id": nid, "input": "image"} for nid, n in prompt.items()
              if n["class_type"] == "LoadImage" and isinstance(n["inputs"].get("image"), str)]
    return {"text": text, "image": images}


def _base_url():
    return os.getenv("COMFYUI_URL", "http://localhost:8188").rstrip("/")


def _fetch_json(url):
    response = httpx.get(_base_url() + url, timeout=15)
    response.raise_for_status()
    return response.json()


def catalog():
    """Live index from the installed ComfyUI template package, never a bundled copy."""
    sections = _fetch_json("/templates/index.json")
    entries = {}
    for section in sections:
        if not isinstance(section, dict):
            continue
        for entry in section.get("templates", []):
            name = entry.get("name", "")
            tags = entry.get("tags", [])
            if not TEMPLATE_NAME.fullmatch(name) or entry.get("openSource") is False or "API" in tags or name.startswith("api_"):
                continue
            media = entry.get("mediaType") or section.get("type")
            if media not in {"image", "video"}:
                continue
            modes = {"Text to Image": "text_image", "Image to Video": "image_video", "Text to Video": "text_video"}
            tags_modes = [modes[t] for t in tags if t in modes]
            mode = tags_modes[0] if len(tags_modes) == 1 else None
            entries[name] = {"id": name, "title": entry.get("title") or name, "description": entry.get("description"),
                             "kind": media, "mode": mode, "tags": tags, "supported": mode is not None,
                             "size": entry.get("size"), "thumbnail": f"/api/workflows-library/{name}/thumbnail",
                             "thumbnail_asset": entry.get("thumbnail"), "media_subtype": entry.get("mediaSubtype"),
                             "license": entry.get("license"), "min_vram_mb": entry.get("min_vram_mb")}
    return list(entries.values())


def steps():
    """Steps the installed ComfyUI really has, for the workflow editor; paid API steps are never offered."""
    empty = {"INT": 0, "FLOAT": 0.0, "STRING": "", "BOOLEAN": False}
    result = []
    for name, spec in sorted(_fetch_json("/object_info").items()):
        if spec.get("api_node") or spec.get("is_api_node") or spec.get("deprecated"):
            continue
        inputs = []
        for group in ("required", "optional"):
            for key, value in (spec.get("input", {}).get(group) or {}).items():
                kind = value[0]  # a list of choices or a type name
                options = value[1] if len(value) > 1 and isinstance(value[1], dict) else {}
                if kind in (DYNAMIC_COMBO, "COMFY_AUTOGROW_V3"):
                    if group == "required":
                        break  # its inputs depend on a choice the editor cannot show
                    continue
                choices = kind if isinstance(kind, list) else options.get("options") if kind == "COMBO" else None
                item = {"name": key, "type": "COMBO" if choices is not None else str(kind), "required": group == "required",
                        "link": choices is None and (kind not in WIDGET_TYPES or bool(options.get("forceInput")))}
                if choices is not None:
                    item["choices"] = [str(choice) for choice in choices]
                if not item["link"]:
                    first = choices[0] if choices else ""
                    item["default"] = options.get("default", options.get("min", empty.get(kind, first))
                                                  if choices is None else first)
                inputs.append(item)
            else:
                continue
            break
        else:
            result.append({"name": name, "title": spec.get("display_name") or name, "category": spec.get("category") or "",
                           "inputs": inputs, "outputs": [kind if isinstance(kind, str) else "COMBO" for kind in spec.get("output") or []]})
    return result


def template_entry(name):
    if not TEMPLATE_NAME.fullmatch(name):
        raise ValueError("Illegal template name")
    entry = next((entry for entry in catalog() if entry["id"] == name), None)
    if not entry:
        raise ValueError("Template does not exist in local catalog")
    return entry


def prepare_template(name):
    entry = template_entry(name)
    if not entry["supported"]:
        raise ValueError("Template input/output type is not supported")
    graph = _fetch_json(f"/templates/{name}.json")
    object_info = _fetch_json("/object_info")
    prompt = convert_template(graph, object_info)
    return {"entry": entry, "workflow": prompt, "required_models": template_models(graph),
            "inputs": input_candidates(prompt)}
