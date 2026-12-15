import base64
import json
from uuid import uuid4

import pytest

from modules.character_engine.cognition import CognitionError, CognitionRun, Snapshot
from modules.character_engine.text_gateway import poll_text, submit_text


def prepared():
    snapshot = Snapshot("character", "actor", "scope", 1, 1, "ollama-model",
                        frozenset(), frozenset(), frozenset(), frozenset())
    return CognitionRun.prepare("operation", snapshot, authorized=True, now=1, deadline=61)


def test_scoped_text_contract_and_typed_output():
    run = prepared()
    ref = str(uuid4())
    history = []

    def claim(original, pending):
        assert original == run and pending.state == "dispatch_pending"
        history.append("durable claim")
        return True

    def transport(method, path, payload, timeout):
        history.append(method)
        assert timeout == 15
        if method == "POST":
            assert path == "/api/modules/self/tasks"
            assert payload == {"capability": "text_generation", "task_type": "text",
                               "timeout_minutes": 1, "input": {
                                   "topic": "fixture context", "model": "ollama-model",
                                   "stream": False, "timeout": 59,
                               }}
            return {"task_id": ref}
        assert path == "/api/modules/self/tasks/" + ref and payload is None
        raw = json.dumps({"schema_version": "1.0", "reply": "Hello", "observations": [],
                          "proposals": [], "intents": []}).encode()
        return {"task_id": ref, "status": "COMPLETED", "output": {"artifacts": [{
            "kind": "text", "filename": "response.txt",
            "data_base64": base64.b64encode(raw).decode(),
        }]}}

    pending = submit_text(run, topic="fixture context", transport=transport,
                          claim_dispatch=claim, now=lambda: 2)
    result = poll_text(pending, transport=transport, authorized=True, now=lambda: 3)
    assert history == ["durable claim", "POST", "GET"]
    assert result.state == "result_ready" and result.result.reply == "Hello"


def test_unknown_dispatch_and_cas_denial_never_repeat_post():
    sent = []

    def timeout(*args):
        sent.append(args)
        raise TimeoutError

    with pytest.raises(CognitionError):
        submit_text(prepared(), topic="test", transport=timeout,
                    claim_dispatch=lambda *_: False, now=lambda: 2)
    assert sent == []
    unknown = submit_text(prepared(), topic="test", transport=timeout,
                          claim_dispatch=lambda *_: True, now=lambda: 2)
    assert unknown.state == "dispatch_unknown"
    with pytest.raises(CognitionError):
        submit_text(unknown, topic="test", transport=timeout,
                    claim_dispatch=lambda *_: True, now=lambda: 3)
    assert len(sent) == 1


def test_output_confusion_and_deadline_fail_closed():
    ref = str(uuid4())
    run = submit_text(prepared(), topic="test", transport=lambda *_: {"task_id": ref},
                      claim_dispatch=lambda *_: True, now=lambda: 2)
    unexpected = lambda *_: pytest.fail("must not access CORE")
    with pytest.raises(CognitionError):
        poll_text(run, transport=unexpected, authorized=False, now=lambda: 3)
    assert poll_text(run, transport=unexpected, authorized=True, now=lambda: 61).state == "timed_out"
    with pytest.raises(CognitionError):
        poll_text(run, authorized=True, now=lambda: 3, transport=lambda *_: {
            "task_id": str(uuid4()), "status": "COMPLETED",
        })
    bad = poll_text(run, authorized=True, now=lambda: 3, transport=lambda *_: {
        "task_id": ref, "status": "COMPLETED", "output": {"artifacts": [
            {"filename": "response.txt", "kind": "text", "data_base64": "!!!"}
        ]},
    })
    assert bad.state == "failed" and bad.failure == "invalid_output"
