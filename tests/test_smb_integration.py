"""Reproducible SMB integration test with real smbclient verifying role-based permission matrix.

Tests the SMB share served by the Samba container against the /vertep_share tree.
Coverage (owner decisions 04.12.2026, 12.12.2026):
1. Admin reads and writes permitted share folders (owner 12.12.2026)
2. Moderator reads only own library folders, no write (#651: no brands/ projection)
3. Deny: foreign brands, work/, models/, .vertep/, anonymous access
4. Dynamic access updates on role/brand change and new brand folder creation
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.smb_integration
SAMBA_DOCKERFILE = ROOT / "docker" / "samba" / "Dockerfile"
SAMBA_IMAGE_TAG = f"vertep-samba-test:{uuid4().hex}"


def run(*args, check=True, **kwargs):
    """Run a shell command with subprocess."""
    return subprocess.run(
        args, check=check, capture_output=True, text=True, timeout=300, **kwargs
    )


def docker(*args, check=True, **kwargs):
    """Run a docker command."""
    return run("docker", *args, check=check, **kwargs)


def smbclient(host, share, user, password, command, port=445, input_data=None):
    """Run smbclient command and return (returncode, stdout, stderr)."""
    env = os.environ.copy()
    env["PASSWD"] = password  # synthetic fixture only; keep it out of process arguments
    cmd = [
        "smbclient",
        f"//{host}/{share}",
        "-U", user,
        "-p", str(port),
        "-c", command,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env, input=input_data)
    return result.returncode, result.stdout, result.stderr


@pytest.fixture(scope="module")
def docker_available():
    """Check if Docker is available."""
    available = shutil.which("docker") is not None
    if available:
        result = run("docker", "info", check=False)
        available = result.returncode == 0
    if not available:
        if os.getenv("VERTEP_REQUIRE_SMB_INTEGRATION_TESTS") == "1":
            pytest.fail("SMB integration tests required but Docker is unavailable")
        pytest.skip("Docker daemon is unavailable")
    return True


@pytest.fixture(scope="module")
def smbclient_available():
    """Check if smbclient is available."""
    if shutil.which("smbclient") is None:
        if os.getenv("VERTEP_REQUIRE_SMB_INTEGRATION_TESTS") == "1":
            pytest.fail("SMB integration tests required but smbclient is unavailable")
        pytest.skip("smbclient not installed")
    return True


@pytest.fixture(scope="module")
def samba_image(docker_available):
    """Build the Samba test image."""
    result = docker("build", "-f", str(SAMBA_DOCKERFILE), "-t", SAMBA_IMAGE_TAG, str(ROOT))
    if result.returncode != 0:
        pytest.fail(f"Failed to build Samba image: {result.stderr}")
    yield SAMBA_IMAGE_TAG
    # Cleanup: remove test image
    docker("image", "rm", "-f", SAMBA_IMAGE_TAG, check=False)


@pytest.fixture(scope="module")
def test_network(samba_image):
    """Create a dedicated Docker network for the test."""
    network_name = f"vertep-smb-test-{uuid4().hex}"
    docker("network", "create", network_name)
    yield network_name
    docker("network", "rm", network_name, check=False)


@pytest.fixture
def share_root(tmp_path_factory):
    """Create a temporary share root with the Vertep layout."""
    root = tmp_path_factory.mktemp("vertep_share")
    # Create the standard Vertep share layout
    (root / "library").mkdir(parents=True)
    (root / "work" / "jobs").mkdir(parents=True)
    (root / "work" / "jobs" / "job1" / "final").mkdir(parents=True)
    (root / "assets" / "brands").mkdir(parents=True)
    (root / "assets" / "characters").mkdir(parents=True)
    (root / "assets" / "workflows").mkdir(parents=True)
    (root / "models" / "ollama").mkdir(parents=True)
    (root / "models" / "comfyui").mkdir(parents=True)
    (root / "models" / "tts").mkdir(parents=True)
    (root / "models" / "stt").mkdir(parents=True)
    (root / "models" / "musetalk").mkdir(parents=True)
    (root / "inbox").mkdir(parents=True)
    (root / ".vertep" / "tmp").mkdir(parents=True)
    (root / "system" / "storage").mkdir(parents=True)
    (root / "knowledge" / "hero").mkdir(parents=True)
    (root / "ai" / "models" / "ollama").mkdir(parents=True)
    (root / "tmp_work" / "jobs" / "job1").mkdir(parents=True)

    # Create brand directories before writing files
    (root / "assets" / "brands" / "brand-a").mkdir(parents=True)
    (root / "assets" / "brands" / "brand-b").mkdir(parents=True)

    # Add some test content
    (root / "library" / "test-video.mp4").write_bytes(b"library-content")
    for brand in ("brand-a", "brand-b"):
        folder = root / "library" / brand
        folder.mkdir()
        (folder / "test-video.mp4").write_bytes(brand.encode("ascii"))
    (root / "inbox" / "incoming.txt").write_text("inbox-content")
    (root / "assets" / "brands" / "brand-a" / "logo.png").write_bytes(b"brand-a-logo")
    (root / "assets" / "brands" / "brand-b" / "logo.png").write_bytes(b"brand-b-logo")
    (root / "work" / "jobs" / "job1" / "final" / "video.mp4").write_bytes(b"work-content")
    (root / "models" / "ollama" / "model.bin").write_bytes(b"model-content")
    (root / ".vertep" / "secret.txt").write_text("secret")
    (root / "knowledge" / "hero" / "book.txt").write_text("knowledge")
    (root / "ai" / "models" / "ollama" / "model.bin").write_bytes(b"model")
    (root / "tmp_work" / "jobs" / "job1" / "video.mp4").write_bytes(b"work")
    (root / "system" / "storage" / "private.txt").write_text("private")

    return root


@pytest.fixture
def samba_config_root(tmp_path_factory):
    """Create a temporary config root for Samba settings."""
    root = tmp_path_factory.mktemp("samba_config")
    (root / "samba").mkdir(parents=True)
    return root


def write_samba_config(config_root, share_root):
    """Write Samba configuration files (settings, smbpasswd, usermap, views, brand-folders)."""
    samba_dir = config_root / "samba"
    samba_dir.mkdir(parents=True, exist_ok=True)

    # settings.json - SMB enabled
    (samba_dir / "settings.json").write_text(json.dumps({"enabled": True}))

    # brand-folders.json - map brand_ids to folder names
    brand_folders = {
        "brand-a": ["brand-a"],
        "brand-b": ["brand-b"],
    }
    (samba_dir / "brand-folders.json").write_text(json.dumps(brand_folders, indent=2))

    # We'll generate smbpasswd, usermap, views dynamically based on test users
    return samba_dir


def generate_nt_hash(password: str) -> str:
    """Generate NT hash for a password (MD4 of UTF-16LE)."""
    from core.share_settings import nt_hash

    return nt_hash(password)


def setup_test_users(samba_dir, users):
    """Set up test users with roles and brands.

    users: list of dicts with keys: login, password, role, brands (list), unix_name, uid
    """
    smbpasswd_lines = []
    usermap_lines = []
    views_lines = []
    accounts = {}

    for user in users:
        unix = user["unix_name"]
        uid = user["uid"]
        nt = generate_nt_hash(user["password"])
        login = user["login"]
        role = user["role"]
        brands = user.get("brands", [])

        # smbpasswd format: name:uid:LMHASH:NTHASH:[UX]:LCT-TIME
        smbpasswd_lines.append(
            f"{unix}:{uid}:{'X'*32}:{nt}:[UX         ]:LCT-{int(time.time()):08X}:"
        )

        # usermap: unix = "Web UI login"
        usermap_lines.append(f'{unix} = "{login}"')

        accounts[login] = {
            "unix": unix,
            "uid": uid,
            "nt": nt,
            "role": role,
            "brands": brands,
        }

    # Use the same projection generator CORE uses, substituting only the
    # temporary fixture's identities and brand-folder registry.
    from core import share_settings
    with patch.object(share_settings, "samba_root", return_value=samba_dir), patch(
        "core.security.user_brands", side_effect=lambda login, role: set(accounts[login]["brands"]),
    ):
        for login, item in accounts.items():
            views_lines.extend(share_settings._view_lines(login, item).splitlines())

    # Write files
    (samba_dir / "smbpasswd").write_text("\n".join(smbpasswd_lines) + "\n")
    (samba_dir / "usermap").write_text("\n".join(usermap_lines) + "\n")
    (samba_dir / "views").write_text("\n".join(views_lines) + "\n")

    # Set permissions (0600 for secret files, 0700 for directory)
    os.chmod(samba_dir, 0o700)
    for name in ("smbpasswd", "usermap", "views", "brand-folders.json", "settings.json"):
        path = samba_dir / name
        if path.exists():
            os.chmod(path, 0o600)

    return accounts


def write_test_file(content: bytes) -> str:
    """Create a temporary file with content and return its path."""
    with tempfile.NamedTemporaryFile(mode="wb", delete=False) as f:
        f.write(content)
        return f.name


@pytest.fixture
def samba_container(smbclient_available, samba_image, test_network, share_root, samba_config_root):
    """Start the Samba container with test configuration."""
    # Set up test users
    users = [
        {
            "login": "admin@vertep",
            "password": "AdminPass123",
            "role": "admin",
            "brands": [],
            "unix_name": "vts20000",
            "uid": 20000,
        },
        {
            "login": "mod-brand-a@vertep",
            "password": "ModPass123",
            "role": "moderator",
            "brands": ["brand-a"],
            "unix_name": "vts20001",
            "uid": 20001,
        },
        {
            "login": "mod-brand-b@vertep",
            "password": "ModPass456",
            "role": "moderator",
            "brands": ["brand-b"],
            "unix_name": "vts20002",
            "uid": 20002,
        },
    ]

    samba_dir = write_samba_config(samba_config_root, share_root)
    setup_test_users(samba_dir, users)

    container_name = f"vertep-smb-test-{uuid4().hex}"

    # Start container
    cmd = [
        "docker", "run", "-d",
        "--name", container_name,
        "--network", test_network,
        "-p", "127.0.0.1::445",
        "-v", f"{share_root}:/share",
        "-v", f"{samba_config_root}:/data/config:ro",
        SAMBA_IMAGE_TAG,
    ]
    result = run(*cmd, check=False)
    if result.returncode != 0:
        pytest.fail(f"Failed to start Samba container: {result.stderr}")

    container_id = result.stdout.strip()

    try:
        port = int(docker("port", container_name, "445/tcp").stdout.strip().removeprefix("127.0.0.1:"))
        admin = users[0]
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            rc, out, _ = smbclient("127.0.0.1", "vertep_share", admin["login"], admin["password"], "ls", port)
            if rc == 0 and "library" in out:
                break
            time.sleep(1)
        else:
            pytest.fail("Disposable Samba share did not become ready")
        yield {
            "container_name": container_name, "container_id": container_id, "host": "127.0.0.1",
            "port": port, "share": "vertep_share", "users": users,
            "samba_config_root": samba_config_root, "share_root": share_root,
        }
    finally:
        docker("rm", "-f", container_name, check=False)


def wait_for_samba_view(host, share, account, port, command, expected, timeout=20):
    """Wait for the observable access view, not an unrelated heartbeat."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rc, output, _ = smbclient(host, share, account["login"], account["password"], command, port)
        if rc == 0 and expected in output:
            return
        time.sleep(1)
    pytest.fail(f"Disposable Samba view did not expose fixture entry {expected!r}")


def test_admin_reads_entire_share(samba_container):
    """Admin can read entire share tree."""
    host = samba_container["host"]
    port = samba_container["port"]
    share = samba_container["share"]
    admin = samba_container["users"][0]

    # List root
    rc, out, err = smbclient(host, share, admin["login"], admin["password"], "ls", port)
    assert rc == 0, f"Admin cannot list root: {err}"
    assert "library" in out
    assert "inbox" in out
    for allowed in ("knowledge", "ai", "tmp_work"):
        assert allowed in out
    for denied in ("system", "assets", "models", "work", "opt"):
        if denied == "work":
            continue  # tmp_work includes this substring; explicit access check below
        assert denied not in out
    for permitted in ("library/test-video.mp4", "knowledge/hero/book.txt",
                      "ai/models/ollama/model.bin", "tmp_work/jobs/job1/video.mp4"):
        rc, out, err = smbclient(host, share, admin["login"], admin["password"], f"get {permitted} -", port)
        assert rc == 0, f"Admin cannot read {permitted}: {err}"
    for denied in ("assets/brands/brand-a/logo.png", "work/jobs/job1/final/video.mp4",
                   "models/ollama/model.bin", "system/storage/private.txt"):
        rc, out, err = smbclient(host, share, admin["login"], admin["password"], f"get {denied} -", port)
        assert rc != 0, f"Admin unexpectedly accessed {denied}"

    # .vertep should be hidden (veto files)
    rc, out, err = smbclient(host, share, admin["login"], admin["password"],
                             "ls .vertep", port)
    assert ".vertep" not in out or rc != 0


def test_admin_writes_inbox(samba_container):
    """Admin can write to inbox/."""
    host = samba_container["host"]
    port = samba_container["port"]
    share = samba_container["share"]
    admin = samba_container["users"][0]

    # Write to inbox - should succeed
    temp_path = write_test_file(b"admin-write-test")
    try:
        rc, out, err = smbclient(host, share, admin["login"], admin["password"],
                                 f"put {temp_path} inbox/test-write.txt", port)
        assert rc == 0, f"Admin cannot write to inbox: {err}"
    finally:
        os.unlink(temp_path)

    # Verify file was written
    rc, out, err = smbclient(host, share, admin["login"], admin["password"],
                             "get inbox/test-write.txt -", port)
    assert rc == 0
    assert "admin-write-test" in out


def test_moderator_reads_own_brands_only(samba_container):
    """Moderator reads only own library folders, no write."""
    host = samba_container["host"]
    port = samba_container["port"]
    share = samba_container["share"]
    mod_a = samba_container["users"][1]  # brand-a moderator

    # List root - should only see library
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls", port)
    assert rc == 0, f"Moderator cannot list: {err}"

    # Should see library
    assert "library" in out

    # #651: assets/brands is no longer projected
    assert "brands" not in out

    # Should NOT see inbox, work, models
    assert "inbox" not in out
    assert "work" not in out
    assert "models" not in out
    for denied in ("knowledge", "ai", "tmp_work", "system"):
        assert denied not in out

    # List library - should only see brand-a
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "cd library; ls", port)
    assert rc == 0
    assert "brand-a" in out
    assert "brand-b" not in out

    # The moderator reads the own-brand folder.
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get library/brand-a/test-video.mp4 -", port)
    assert rc == 0, f"Moderator cannot read own brand folder: {err}"

    # Try to read brand-b - should fail (not in view)
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get library/brand-b/test-video.mp4 -", port)
    assert rc != 0, "Moderator should not access foreign brand"

    # Try to write anywhere - should fail (moderators are read-only)
    temp_path = write_test_file(b"mod-write-attempt")
    try:
        # Try to write to inbox
        rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                                 f"put {temp_path} inbox/mod-write.txt", port)
        assert rc != 0, "Moderator should not write to inbox"

        # Try to write to library
        rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                                 f"put {temp_path} library/mod-write.txt", port)
        assert rc != 0, "Moderator should not write to library"
    finally:
        os.unlink(temp_path)


def test_deny_foreign_brands_work_models_vertep_anonymous(samba_container):
    """Deny access to: foreign brands, work/, models/, .vertep/, anonymous."""
    host = samba_container["host"]
    port = samba_container["port"]
    share = samba_container["share"]
    mod_a = samba_container["users"][1]  # brand-a moderator

    # Foreign brand (brand-b) - should not be visible/accessible
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "cd library; ls", port)
    assert rc == 0
    assert "brand-b" not in out, "Foreign brand should not be visible"

    # Try to access brand-b directly
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get library/brand-b/test-video.mp4 -", port)
    assert rc != 0, "Foreign brand assets should be denied"

    # work/ - should not be visible
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls", port)
    assert "work" not in out, "work/ should not be visible to moderator"

    # models/ - should not be visible
    assert "models" not in out, "models/ should not be visible to moderator"

    # .vertep/ - should be hidden (veto files) for everyone
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "ls .vertep", port)
    assert rc != 0 or ".vertep" not in out, ".vertep should be hidden"

    # Anonymous access - should fail
    rc, out, err = smbclient(host, share, "guest", "", "ls", port)
    assert rc != 0, "Anonymous access should be denied"

    # Invalid credentials - should fail
    rc, out, err = smbclient(host, share, mod_a["login"], "wrongpassword", "ls", port)
    assert rc != 0, "Invalid credentials should be denied"


def test_dynamic_access_updates_on_role_change(samba_container):
    """Dynamic access updates when role changes (moderator -> admin)."""
    host = samba_container["host"]
    port = samba_container["port"]
    share = samba_container["share"]
    mod_a = samba_container["users"][1]
    samba_config_root = samba_container["samba_config_root"]

    # Initially moderator can only see brand-a
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "cd library; ls", port)
    assert rc == 0
    assert "brand-a" in out
    assert "brand-b" not in out

    # Change role: update the user to admin (simulate role change)
    samba_dir = samba_config_root / "samba"
    users = [
        {
            "login": "admin@vertep",
            "password": "AdminPass123",
            "role": "admin",
            "brands": [],
            "unix_name": "vts20000",
            "uid": 20000,
        },
        {
            "login": "mod-brand-a@vertep",
            "password": "ModPass123",
            "role": "admin",  # Changed to admin
            "brands": ["brand-a"],
            "unix_name": "vts20001",
            "uid": 20001,
        },
        {
            "login": "mod-brand-b@vertep",
            "password": "ModPass456",
            "role": "moderator",
            "brands": ["brand-b"],
            "unix_name": "vts20002",
            "uid": 20002,
        },
    ]

    setup_test_users(samba_dir, users)

    # Wait for Samba to reload (watch loop runs every 5 seconds)
    wait_for_samba_view(host, share, mod_a, port, "ls", "inbox")

    # Now moderator (promoted to admin) should see everything
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls", port)
    assert rc == 0
    assert "tmp_work" in out, "Promoted admin should see tmp_work/"
    assert "ai" in out and "knowledge" in out
    assert "models" not in out and "assets" not in out
    assert "inbox" in out, "Promoted admin should see inbox/"

    # And should be able to write
    temp_path = write_test_file(b"promoted-write")
    try:
        rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                                 f"put {temp_path} library/promoted-write.txt", port)
        assert rc == 0, "Promoted admin should be able to write"
    finally:
        os.unlink(temp_path)


def test_dynamic_access_updates_on_brand_change(samba_container):
    """Dynamic access updates when brand assignment changes."""
    host = samba_container["host"]
    port = samba_container["port"]
    share = samba_container["share"]
    mod_a = samba_container["users"][1]  # brand-a moderator
    samba_config_root = samba_container["samba_config_root"]

    # Initially moderator sees only brand-a
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "cd library; ls", port)
    assert rc == 0
    assert "brand-a" in out
    assert "brand-b" not in out

    # Change brand assignment: give moderator access to brand-b as well
    samba_dir = samba_config_root / "samba"
    users = [
        {
            "login": "admin@vertep",
            "password": "AdminPass123",
            "role": "admin",
            "brands": [],
            "unix_name": "vts20000",
            "uid": 20000,
        },
        {
            "login": "mod-brand-a@vertep",
            "password": "ModPass123",
            "role": "moderator",
            "brands": ["brand-a", "brand-b"],  # Added brand-b
            "unix_name": "vts20001",
            "uid": 20001,
        },
        {
            "login": "mod-brand-b@vertep",
            "password": "ModPass456",
            "role": "moderator",
            "brands": ["brand-b"],
            "unix_name": "vts20002",
            "uid": 20002,
        },
    ]

    setup_test_users(samba_dir, users)

    # Wait for Samba to reload
    wait_for_samba_view(host, share, mod_a, port, "cd library; ls", "brand-b")

    # Now moderator should see both brands
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "cd library; ls", port)
    assert rc == 0
    assert "brand-a" in out
    assert "brand-b" in out, "Moderator should see newly assigned brand-b"

    # And access brand-b assets
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get library/brand-b/test-video.mp4 -", port)
    assert rc == 0, "Moderator should access newly assigned brand-b assets"


def test_new_brand_folder_creation(samba_container):
    """New brand folder creation is immediately visible to authorized moderator."""
    host = samba_container["host"]
    port = samba_container["port"]
    share = samba_container["share"]
    mod_a = samba_container["users"][1]  # brand-a moderator
    samba_config_root = samba_container["samba_config_root"]
    share_root = samba_container["share_root"]

    # Initially moderator sees only brand-a in library/
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "cd library; ls", port)
    assert rc == 0
    assert "brand-a" in out
    assert "brand-c" not in out

    # Add a new library folder owned by brand-a; the brand assignment stays unchanged.
    (share_root / "library" / "brand-c").mkdir()
    (share_root / "library" / "brand-c" / "video.mp4").write_bytes(b"library-alias")

    # Update brand-folders.json to include brand-c for brand-a moderator
    samba_dir = samba_config_root / "samba"
    brand_folders = {
        "brand-a": ["brand-a", "brand-c"],  # brand-a now has brand-c folder too
        "brand-b": ["brand-b"],
    }
    (samba_dir / "brand-folders.json").write_text(json.dumps(brand_folders, indent=2))
    os.chmod(samba_dir / "brand-folders.json", 0o600)

    # Regenerate views (need to update the views file)
    users = [
        {
            "login": "admin@vertep",
            "password": "AdminPass123",
            "role": "admin",
            "brands": [],
            "unix_name": "vts20000",
            "uid": 20000,
        },
        {
            "login": "mod-brand-a@vertep",
            "password": "ModPass123",
            "role": "moderator",
            "brands": ["brand-a"],  # Still brand-a, but brand-a now has brand-c folder
            "unix_name": "vts20001",
            "uid": 20001,
        },
        {
            "login": "mod-brand-b@vertep",
            "password": "ModPass456",
            "role": "moderator",
            "brands": ["brand-b"],
            "unix_name": "vts20002",
            "uid": 20002,
        },
    ]
    setup_test_users(samba_dir, users)

    # Wait for Samba to reload
    wait_for_samba_view(host, share, mod_a, port, "cd library; ls", "brand-c")

    # The new library folder becomes visible after CORE regenerates the projection.
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "cd library; ls", port)
    assert rc == 0
    assert "brand-c" in out, "New brand folder should be visible"

    # And access it
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get library/brand-c/video.mp4 -", port)
    assert rc == 0, "Should access new brand folder"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])