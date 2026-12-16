"""Anonymous toy numerical fixtures only; no personas or private package data."""

import hashlib
import io
import json
import unittest
import warnings
from datetime import datetime
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from modules.character_engine.ce6_preflight import PreflightError, preflight


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fixture(*, quarantine=False, mutate=lambda m: None, payload=None, extra=()):
    if payload is None:
        payload = b'{"source_id":"toy","age_base":32,"place":null}' if quarantine else b'{"unknown":null}'
    manifest = {
        "schema_version": "character-package/1", "package_id": "toy-fixture", "version": "0.1.0",
        "fictional": True, "purpose": "metadata_quarantine" if quarantine else "synthetic_fixture",
        "completeness": "incomplete" if quarantine else "fixture",
        "identity": {"slug": "toy", "authority": "characters"},
        "required_features": [],
        "missing_sections": ["memory"] if quarantine else [],
        "provenance": [{
            "source_id": "toy", "source_version": "1",
            "kind": "design_metadata" if quarantine else "synthetic",
            "rights_status": "unconfirmed" if quarantine else "synthetic_only",
        }],
        "files": {"state.json": {"bytes": len(payload), "sha256": sha(payload), "source_ids": ["toy"]}},
    }
    mutate(manifest)
    out = io.BytesIO()
    with warnings.catch_warnings(), ZipFile(out, "w") as archive:
        warnings.simplefilter("ignore", UserWarning)
        for name, raw in (("manifest.json", json.dumps(manifest)), ("state.json", payload), *extra):
            archive.writestr(ZipInfo(name, datetime(1980, 1, 1).timetuple()[:6]), raw, compress_type=ZIP_DEFLATED)
    return out.getvalue()


class CE6PreflightTests(unittest.TestCase):
    def validate(self, data):
        return preflight(data, expected_sha256=sha(data))

    def test_receipt_is_offline_only_and_redacted(self):
        data = fixture()
        receipt = self.validate(data)
        self.assertEqual(receipt.status, "OFFLINE_FIXTURE")
        self.assertEqual(receipt.files, ("state.json",))
        self.assertEqual(receipt.archive_sha256, sha(data))
        self.assertFalse(receipt.activation_allowed)
        self.assertNotIn("toy", repr(receipt))

    def test_quarantine_keeps_missing_marker_and_rejects_text(self):
        quarantine = self.validate(fixture(quarantine=True))
        self.assertEqual(quarantine.status, "QUARANTINED")
        self.assertEqual(quarantine.missing_sections, ("memory",))
        self.assertFalse(quarantine.activation_allowed)
        with self.assertRaisesRegex(PreflightError, "non-design"):
            self.validate(fixture(quarantine=True, payload=b'{"source_id":"toy","goals":"sample"}'))

    def test_archive_shape_and_trusted_sha_are_checked(self):
        data = fixture()
        with self.assertRaisesRegex(PreflightError, "archive digest"):
            preflight(data, expected_sha256="0" * 64)
        for invalid in (
            b"prefix" + data, data + b"trailer", fixture(extra=(("state.json", b"x"),)),
            fixture(extra=(("signature.json", b"{}"),)), fixture(extra=(("../state.json", b"{}"),)),
            fixture(payload=b" " * (64 * 1024 + 1)),
        ):
            with self.subTest(length=len(invalid)), self.assertRaises(PreflightError):
                self.validate(invalid)

    def test_integrity_provenance_fields_and_json_fail_closed(self):
        transforms = (
            lambda m: m["files"]["state.json"].update(sha256="0" * 64),
            lambda m: m["files"]["state.json"].update(bytes=True),
            lambda m: m["files"]["state.json"].update(source_ids=["other"]),
            lambda m: m["provenance"][0].update(rights_status="revoked"),
            lambda m: m.update(required_features=["module-activation"]),
            lambda m: m.update(purpose="author_seed", completeness="complete"),
        )
        for mutate in transforms:
            with self.subTest(mutate=mutate), self.assertRaises(PreflightError):
                self.validate(fixture(mutate=mutate))
        for payload in (b'{"x":0,"x":1}', b'[1e9999]', b'[NaN]'):
            with self.subTest(payload=payload), self.assertRaises(PreflightError):
                self.validate(fixture(payload=payload))
