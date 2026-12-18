import base64
import json
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from core.node_registry import (create_registration_token, enroll_node, registered_nodes,
                                create_node_csr, record_self_test, renew_node, revoke_node,
                                verify_node_certificate, verify_node_token,
                                rotate_node_credentials, set_node_capabilities)


pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="node PKI integration tests require openssl"
)


def test_unassigned_node_enrolls_without_implicit_workload_permissions(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token()
    csr = create_node_csr("node-01", tmp_path / "client-pki")
    result = enroll_node(token["token"], "node-01", ["image_generation"], {}, "1.5.0", csr)
    assert "role" not in token
    assert "role" not in result
    assert "role" not in registered_nodes()[0]
    assert result["configuration"]["capabilities"] == []
    assert registered_nodes()[0]["capabilities"] == []
    assert verify_node_token(result["jwt"], "node-01")
    claims = result["jwt"].split(".")[1]
    assert "role" not in json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))


def test_manually_granted_capability_is_preserved_in_registered_node(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token()["token"]
    csr = create_node_csr("node-01", tmp_path / "client-pki")
    initial = enroll_node(token, "node-01", ["image_generation"], {}, "1.5.0", csr)

    set_node_capabilities("node-01", ["image_generation"])
    path = tmp_path / "node-registry.json"
    previous_format = json.loads(path.read_text(encoding="utf-8"))
    previous_format["nodes"]["node-01"]["role"] = "worker"
    path.write_text(json.dumps(previous_format), encoding="utf-8")
    record = registered_nodes()[0]
    assert record["capabilities"] == ["image_generation"]
    assert record["certificate_serial"] == initial["certificate_serial"]
    assert verify_node_token(initial["jwt"], "node-01")
    assert verify_node_certificate("node-01", initial["certificate_serial"])


def test_registration_token_is_one_time_and_issues_bound_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token(ttl_seconds=900)
    csr = create_node_csr("node-image-01", tmp_path / "client-pki")
    assert token["token"].startswith("VT-")
    # Hardware and advertised capabilities do not authorize any workload.
    enrolled = enroll_node(token["token"], "node-image-01",
                           ["image_generation", "quantum_ray_tracing"],
                           {"gpu": "Tesla P100", "vram_mb": 16384, "cuda": "12.6"}, "1.3.0", csr)
    assert enrolled["status"] == "READY"
    assert enrolled["certificate"].startswith("-----BEGIN CERTIFICATE-----")
    assert enrolled["core_certificate"].startswith("-----BEGIN CERTIFICATE-----")
    assert "private_key" not in enrolled
    assert (tmp_path / "client-pki/node.key").is_file()
    certificate = tmp_path / "issued.crt"
    certificate.write_text(enrolled["certificate"])
    details = subprocess.run(["openssl", "x509", "-in", str(certificate), "-text", "-noout"],
                             check=True, capture_output=True, text=True).stdout
    assert "TLS Web Client Authentication" in details
    assert "spiffe://vertep/node/node-image-01" in details
    assert verify_node_token(enrolled["jwt"], "node-image-01")
    original_serial = registered_nodes()[0]["certificate_serial"]
    assert verify_node_certificate("node-image-01", original_serial)
    assert verify_node_certificate("node-image-01", "0x00" + original_serial.lower())
    assert not verify_node_certificate("node-image-01", "DEADBEEF")
    assert not verify_node_token(enrolled["jwt"], "node-image-02")
    assert verify_node_token(enrolled["worker_secret"], "node-image-01")
    with pytest.raises(PermissionError, match="already used"):
        enroll_node(token["token"], "node-image-02", [], {}, "1.3.0", create_node_csr("node-image-02", tmp_path / "pki2"))
    assert registered_nodes()[0]["capabilities"] == []
    assert "secret_hash" not in registered_nodes()[0]
    assert token["token"] not in (tmp_path / "node-registry.json").read_text()
    renewed = renew_node("node-image-01", csr)
    renewed_serial = registered_nodes()[0]["certificate_serial"]
    assert renewed_serial != original_serial
    assert not verify_node_certificate("node-image-01", original_serial)
    assert verify_node_certificate("node-image-01", renewed_serial)
    assert renewed["jwt"] != enrolled["jwt"]
    assert not verify_node_token(enrolled["jwt"], "node-image-01")
    assert verify_node_token(renewed["jwt"], "node-image-01")
    crl = tmp_path / "node-ca.crl"
    crl_text = subprocess.run(["openssl", "crl", "-in", str(crl), "-text", "-noout"],
                              check=True, capture_output=True, text=True).stdout
    assert original_serial.lower().lstrip("0") in crl_text.lower().replace(":", "").lstrip("0")
    revoke_node("node-image-01")
    assert not verify_node_certificate("node-image-01", renewed_serial)
    assert not verify_node_token(renewed["jwt"], "node-image-01")
    assert not verify_node_token(renewed["worker_secret"], "node-image-01")
    crl_text = subprocess.run(["openssl", "crl", "-in", str(crl), "-text", "-noout"],
                              check=True, capture_output=True, text=True).stdout.lower().replace(":", "")
    assert renewed_serial.lower().lstrip("0") in crl_text


def test_expired_certificate_is_rejected_even_with_matching_serial(monkeypatch, tmp_path):
    """Issue #84: serial binding alone must not keep an expired certificate
    trusted once the stored expiry is in the past."""
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token(ttl_seconds=900)
    csr = create_node_csr("node-image-01", tmp_path / "client-pki")
    enrolled = enroll_node(token["token"], "node-image-01", ["image_generation"], {}, "1.5.0", csr)
    serial = registered_nodes()[0]["certificate_serial"]
    assert verify_node_certificate("node-image-01", serial)

    registry_path = tmp_path / "node-registry.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    registry["nodes"]["node-image-01"]["certificate_expires_at"] = "Aug 20 12:00:00 2020 GMT"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    assert not verify_node_certificate("node-image-01", serial)


def test_issued_certificate_carries_san_and_expiry(monkeypatch, tmp_path):
    """Issue #84: the disposable PKI acceptance also requires the issued
    certificate to carry the node SPIFFE SAN and a bounded validity window."""
    from cryptography import x509

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token(ttl_seconds=900)
    csr = create_node_csr("text-01", tmp_path / "client-pki")
    enrolled = enroll_node(token["token"], "text-01", ["text_generation"], {}, "1.5.0", csr)
    certificate = x509.load_pem_x509_certificate(enrolled["certificate"].encode())
    san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    uris = list(san.get_values_for_type(x509.UniformResourceIdentifier))
    assert "spiffe://vertep/node/text-01" in uris

    not_after, not_before = certificate.not_valid_after_utc, certificate.not_valid_before_utc
    assert not_after > not_before
    assert (not_after - not_before).days <= 400
    assert not certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca


def test_legacy_record_transition_preserves_only_explicit_capabilities(monkeypatch, tmp_path):
    from core.node_registry import _load, _save

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    registry = _load()
    registry["nodes"].update({
        "node-explicit": {"node_id": "node-explicit", "role": "worker",
                          "capabilities": ["image_generation"], "certificate_serial": "0A",
                          "credential_generation": 3},
        "node-unproven": {"node_id": "node-unproven", "role": "text",
                          "capabilities": ["text_generation"], "certificate_serial": "0B",
                          "credential_generation": 2},
        "node-managed": {"node_id": "node-managed", "role": "text",
                         "capabilities_managed": True, "capabilities": ["text_generation"],
                         "certificate_serial": "0C", "credential_generation": 4},
    })
    _save(registry)
    records = {record["node_id"]: record for record in registered_nodes()}
    assert records["node-explicit"]["capabilities"] == ["image_generation"]
    assert records["node-unproven"]["capabilities"] == []
    assert records["node-managed"]["capabilities"] == ["text_generation"]
    assert [(records[n]["certificate_serial"], records[n]["credential_generation"])
            for n in ("node-explicit", "node-unproven", "node-managed")] == [("0A", 3), ("0B", 2), ("0C", 4)]
    assert all("role" not in record for record in records.values())


def test_self_test_records_runtime_status(monkeypatch, tmp_path):
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token(ttl_seconds=900)
    csr = create_node_csr("node-image-01", tmp_path / "client-pki")
    enroll_node(token["token"], "node-image-01", ["image_generation"],
                {"gpu": "RTX 4090", "vram_mb": 24576}, "1.5.0", csr)
    assert registered_nodes()[0]["runtime_status"] == "PENDING_SELF_TEST"
    record = record_self_test("node-image-01", "passed", ["image_generation", "image_upscale"])
    assert record["runtime_status"] == "ONLINE"
    node = registered_nodes()[0]
    assert node["runtime_status"] == "ONLINE"
    assert node["self_test_capabilities"] == ["image_generation", "image_upscale"]
    failed = record_self_test("node-image-01", "failed", ["image_generation"])
    assert failed["runtime_status"] == "OFFLINE"
    assert registered_nodes()[0]["runtime_status"] == "OFFLINE"
    with pytest.raises(ValueError):
        record_self_test("node-image-01", "weird", [])
    with pytest.raises(KeyError):
        record_self_test("no-such-node", "passed", [])


def test_workers_listing_propagates_registry_runtime_status(monkeypatch, tmp_path):
    """Issue #80: list durable self-test status even without a live heartbeat."""
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))

    from core.node_registry import _save, _load
    from core.api.workers import workers as workers_listing

    modules = {"audio": "speech_synthesis", "publisher": "publishing",
               "monitoring": "metrics", "backup": "backup",
               "text": "text_generation", "image": "image_generation"}
    registry = _load()
    for module, capability in modules.items():
        node_id = f"node-{module}-01"
        registry["nodes"][node_id] = {
            "node_id": node_id, "capabilities": [capability],
            "hardware": {}, "version": "1.0.0", "secret_hash": "x", "status": "READY",
            "runtime_status": "PENDING_SELF_TEST", "self_test_capabilities": [],
            "last_self_test_at": None, "credential_generation": 1,
            "certificate_serial": "0A", "certificate_expires_at": "2030-01-01T00:00:00+00:00",
            "registered_at": "2026-09-29T00:00:00+00:00"}
    _save(registry)

    listed = {item.get("node_id") or item.get("node_name"): item for item in workers_listing()}
    for module in modules:
        assert listed[f"node-{module}-01"]["runtime_status"] == "PENDING_SELF_TEST"
        assert "role" not in listed[f"node-{module}-01"]

    for module, capability in modules.items():
        record_self_test(f"node-{module}-01", "passed", [capability])
    listed = {item.get("node_id") or item.get("node_name"): item for item in workers_listing()}
    assert all(listed[f"node-{module}-01"]["runtime_status"] == "ONLINE" for module in modules)


def test_lost_response_retry_reissues_credentials_for_same_node(monkeypatch, tmp_path):
    """Issue #80: a node that committed its enrollment but lost the response must be
    able to retry with the same enrollment id instead of deadlocking on a burned token."""
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token(ttl_seconds=900)
    csr = create_node_csr("node-image-01", tmp_path / "client-pki")
    first = enroll_node(token["token"], "node-image-01", ["image_generation"], {}, "1.5.0", csr,
                        enrollment_id="enroll-abc123")

    second = enroll_node(token["token"], "node-image-01", ["image_generation"], {}, "1.5.0", csr,
                         enrollment_id="enroll-abc123")
    assert second["worker_secret"] != first["worker_secret"]
    assert second["jwt"] != first["jwt"]
    assert second["certificate_serial"] != first["certificate_serial"]
    assert verify_node_token(second["worker_secret"], "node-image-01")
    assert not verify_node_token(first["worker_secret"], "node-image-01")
    assert verify_node_certificate("node-image-01", second["certificate_serial"])
    assert not verify_node_certificate("node-image-01", first["certificate_serial"])
    assert registered_nodes()[0]["runtime_status"] == "PENDING_SELF_TEST"
    # The enrollment key is stored only as an HMAC.
    assert "enroll-abc123" not in (tmp_path / "node-registry.json").read_text(encoding="utf-8")


def test_reenrolling_a_known_node_revokes_its_previous_certificate(monkeypatch, tmp_path):
    """A node re-enrolled with a fresh token must lose the certificate it held."""
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    first_token = create_registration_token(ttl_seconds=900)
    first = enroll_node(first_token["token"], "node-image-01", ["image_generation"], {}, "1.5.0",
                        create_node_csr("node-image-01", tmp_path / "client-pki"))
    assert verify_node_certificate("node-image-01", first["certificate_serial"])

    second_token = create_registration_token(ttl_seconds=900)
    second = enroll_node(second_token["token"], "node-image-01", ["image_generation"], {}, "1.5.0",
                         create_node_csr("node-image-01", tmp_path / "client-pki"))
    assert second["certificate_serial"] != first["certificate_serial"]
    assert verify_node_certificate("node-image-01", second["certificate_serial"])
    assert not verify_node_certificate("node-image-01", first["certificate_serial"])
    from cryptography import x509
    crl = x509.load_pem_x509_crl((tmp_path / "node-ca.crl").read_bytes())
    # CRL serials are rendered as bare hex, so a stored serial with a leading
    # zero ("0A18…") must be compared in the same normalised form.
    def _normalise(serial: str) -> str:
        return serial.upper().lstrip("0") or "0"

    revoked = {_normalise(format(entry.serial_number, "X")) for entry in crl}
    assert _normalise(first["certificate_serial"]) in revoked
    assert _normalise(second["certificate_serial"]) not in revoked


def test_postgres_rotation_revokes_the_outgoing_certificate(monkeypatch, tmp_path):
    """On the PostgreSQL backend the rotation must still CRL the old certificate.

    The rotation clears ``certificate_serial`` in the same statement, so the value
    has to be read before the UPDATE; reading it back afterwards would silently
    leave the previous certificate trusted.
    """
    from core import node_registry

    # Materialise a real CA so the CRL rewrite after rotation is exercised.
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token(ttl_seconds=900)
    csr = create_node_csr("node-image-01", tmp_path / "client-pki")
    enroll_node(token["token"], "node-image-01", ["image_generation"], {}, "1.5.0", csr)

    statements = []

    class Cursor:
        def __init__(self, connection):
            self._connection = connection

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, sql, params=()):
            statements.append((" ".join(str(sql).split()), params))
            return self

        def fetchone(self):
            if "SELECT certificate_serial FROM registered_nodes" in statements[-1][0]:
                return {"certificate_serial": "0AABBCC"}
            if "UPDATE registered_nodes SET secret_hash=''" in statements[-1][0]:
                return {"node_id": "node-image-01", "capabilities": ["image_generation"],
                        "hardware": {}, "version": "1.5.0", "status": "READY",
                        "credential_generation": 2, "certificate_serial": None,
                        "certificate_expires_at": None, "runtime_status": "PENDING_SELF_TEST",
                        "last_self_test_at": None, "registered_at": "2026-09-29T00:00:00+00:00",
                        "revoked_at": None}
            return None

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def cursor(self, row_factory=None):
            return Cursor(self)

        def execute(self, sql, params=()):
            statements.append((" ".join(str(sql).split()), params))
            return self

        def fetchone(self):
            return None

        def fetchall(self):
            if "FROM node_revoked_certificates" in statements[-1][0]:
                return [("0AABBCC", "2026-09-30T00:00:00+00:00")]
            return []

    psycopg = SimpleNamespace(connect=lambda *a, **k: Connection())
    rows = SimpleNamespace(dict_row=lambda row: row)
    psycopg.rows = rows
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setitem(sys.modules, "psycopg", psycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", rows)
    monkeypatch.setattr(node_registry, "_postgres_enabled", lambda: True)

    result = rotate_node_credentials("node-image-01")

    assert result["node_id"] == "node-image-01"
    assert result["credential_generation"] == 2
    # The outgoing certificate must be revoked, and the read must precede the UPDATE.
    crl = [entry for entry in statements if "node_revoked_certificates" in entry[0]]
    assert crl and crl[0][1][0] == "0AABBCC"
    select_index = next(i for i, entry in enumerate(statements)
                        if "SELECT certificate_serial FROM registered_nodes" in entry[0])
    update_index = next(i for i, entry in enumerate(statements)
                        if "UPDATE registered_nodes SET secret_hash=''" in entry[0])
    assert select_index < update_index


def test_lost_response_retry_requires_the_same_node_and_key(monkeypatch, tmp_path):
    """A burned token must not become a universal re-enrollment bypass."""
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token(ttl_seconds=900)
    csr = create_node_csr("node-image-01", tmp_path / "client-pki")
    enroll_node(token["token"], "node-image-01", ["image_generation"], {}, "1.5.0", csr,
                enrollment_id="enroll-abc123")
    with pytest.raises(PermissionError, match="already used"):
        enroll_node(token["token"], "node-image-02", ["image_generation"], {}, "1.5.0",
                    create_node_csr("node-image-02", tmp_path / "pki2"), enrollment_id="enroll-abc123")
    with pytest.raises(PermissionError, match="already used"):
        enroll_node(token["token"], "node-image-01", ["image_generation"], {}, "1.5.0", csr,
                    enrollment_id="enroll-zzz999")
    with pytest.raises(PermissionError, match="already used"):
        enroll_node(token["token"], "node-image-01", ["image_generation"], {}, "1.5.0", csr)


def test_rotate_invalidates_credentials_until_the_node_renews(monkeypatch, tmp_path):
    """Issue #80: the advertised `rotate` action must actually work end to end."""
    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token(ttl_seconds=900)
    csr = create_node_csr("node-image-01", tmp_path / "client-pki")
    enrolled = enroll_node(token["token"], "node-image-01", ["image_generation"], {}, "1.5.0", csr)
    serial = registered_nodes()[0]["certificate_serial"]

    rotated = rotate_node_credentials("node-image-01")
    assert rotated["node_id"] == "node-image-01"
    assert rotated["runtime_status"] == "PENDING_SELF_TEST"
    assert not verify_node_token(enrolled["jwt"], "node-image-01")
    assert not verify_node_token(enrolled["worker_secret"], "node-image-01")
    assert not verify_node_certificate("node-image-01", serial)
    crl_text = subprocess.run(["openssl", "crl", "-in", str(tmp_path / "node-ca.crl"),
                               "-text", "-noout"], check=True,
                              capture_output=True, text=True).stdout.lower().replace(":", "")
    assert serial.lower().lstrip("0") in crl_text

    renewed = renew_node("node-image-01", csr)
    assert verify_node_token(renewed["worker_secret"], "node-image-01")
    with pytest.raises(KeyError):
        rotate_node_credentials("no-such-node")
    revoke_node("node-image-01")
    with pytest.raises(KeyError):
        rotate_node_credentials("node-image-01")


def test_rotate_action_endpoint_succeeds(monkeypatch, tmp_path):
    """The /api/nodes/{id}/actions `rotate` action must not fail with 422."""
    from fastapi import HTTPException

    from core.api.nodes import control_node
    from core.models import NodeAction
    from core.state import store

    monkeypatch.setenv("CONFIG_ROOT", str(tmp_path))
    token = create_registration_token(ttl_seconds=900)
    csr = create_node_csr("node-image-01", tmp_path / "client-pki")
    enroll_node(token["token"], "node-image-01", ["image_generation"], {}, "1.5.0", csr)
    store.save_worker({"node_id": "node-image-01", "node_name": "node-image-01",
                       "status": "READY", "last_seen": "2026-09-29T00:00:00+00:00",
                       "capabilities": ["image_generation"]})
    try:
        result = control_node("node-image-01", NodeAction(action="rotate", reason="compromise"))
        assert result["node_id"] == "node-image-01"
        assert registered_nodes()[0]["runtime_status"] == "PENDING_SELF_TEST"
        # A rotate for an unknown node is a 404, never a silent success.
        with pytest.raises(HTTPException) as error:
            control_node("no-such-node", NodeAction(action="rotate"))
        assert error.value.status_code == 404
    finally:
        store.workers.pop("node-image-01", None)
