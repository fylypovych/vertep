"""Generate the reproducible unsigned CE4 lab fixture to standard output."""

import hashlib
import io
import json
import sys
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from .package import FORMAT


def _canonical_json(value):
    return (json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")


def build_fixture() -> bytes:
    """Return a lab-only archive with synthetic trust values and no identity."""
    personality = _canonical_json(
        {"traits": {"trust": {"value": "98.0000", "min": "95.0000", "max": "100.0000", "protected": True}}}
    )
    manifest = _canonical_json(
        {"format": FORMAT, "source": "synthetic", "files": {"personality.json": hashlib.sha256(personality).hexdigest()}}
    )
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_STORED) as archive:
        for name, payload in (("manifest.json", manifest), ("personality.json", personality)):
            member = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, payload)
    return buffer.getvalue()


if __name__ == "__main__":
    sys.stdout.buffer.write(build_fixture())
