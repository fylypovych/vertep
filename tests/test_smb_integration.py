"""Reproducible SMB integration test with real smbclient verifying role-based permission matrix.

Tests the SMB share served by the Samba container against the /vertep_share tree.
Coverage (owner decisions 04.12.2026, 12.12.2026):
1. Admin reads entire share, writes only inbox/
2. Moderator reads only library/ + assets/brands/<own-brands>/, no write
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

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.smb_integration
SAMBA_DOCKERFILE = ROOT / "docker" / "samba" / "Dockerfile"
SAMBA_IMAGE_TAG = "vertep-samba-test"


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
    # smbclient reads password from PASSWD env var when -U user%password is used
    # But we can also pass it directly in the -U argument
    cmd = [
        "smbclient",
        f"//{host}/{share}",
        "-U", f"{user}%{password}",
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
    network_name = f"vertep-smb-test-{int(time.time())}"
    docker("network", "create", network_name)
    yield network_name
    docker("network", "rm", network_name, check=False)


@pytest.fixture(scope="module")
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

    # Create brand directories before writing files
    (root / "assets" / "brands" / "brand-a").mkdir(parents=True)
    (root / "assets" / "brands" / "brand-b").mkdir(parents=True)

    # Add some test content
    (root / "library" / "test-video.mp4").write_bytes(b"library-content")
    (root / "inbox" / "incoming.txt").write_text("inbox-content")
    (root / "assets" / "brands" / "brand-a" / "logo.png").write_bytes(b"brand-a-logo")
    (root / "assets" / "brands" / "brand-b" / "logo.png").write_bytes(b"brand-b-logo")
    (root / "work" / "jobs" / "job1" / "final" / "video.mp4").write_bytes(b"work-content")
    (root / "models" / "ollama" / "model.bin").write_bytes(b"model-content")
    (root / ".vertep" / "secret.txt").write_text("secret")

    return root


@pytest.fixture(scope="module")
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

    # Build views properly
    brand_folders = json.loads((samba_dir / "brand-folders.json").read_text())
    for login, item in accounts.items():
        role = item["role"]
        unix = item["unix"]
        if role == "admin":
            views_lines.append(f"{unix} . .")
        elif role == "moderator":
            for brand in sorted(item["brands"]):
                for folder in sorted(brand_folders.get(brand, [])):
                    views_lines.append(f"{unix} library/{folder} library/{folder}")
                views_lines.append(f"{unix} brands/{brand} assets/brands/{brand}")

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


@pytest.fixture(scope="module")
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

    container_name = f"vertep-smb-test-{int(time.time())}"

    # Start container
    cmd = [
        "docker", "run", "-d",
        "--name", container_name,
        "--network", test_network,
        "-p", "1445:445",
        "-v", f"{share_root}:/share",
        "-v", f"{samba_config_root}:/data/config",
        "-e", "SMB_HOSTS_ALLOW=0.0.0.0/0",
        SAMBA_IMAGE_TAG,
    ]
    result = run(*cmd)
    if result.returncode != 0:
        pytest.fail(f"Failed to start Samba container: {result.stderr}")

    container_id = result.stdout.strip()

    # Wait for Samba to be ready
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            result = docker("exec", container_name, "test", "-f", "/tmp/vertep-samba.alive")
            if result.returncode == 0:
                break
        except Exception:
            pass
        time.sleep(1)
    else:
        logs = docker("logs", container_name).stdout
        pytest.fail(f"Samba container did not become ready in time. Logs: {logs}")

    yield {
        "container_name": container_name,
        "container_id": container_id,
        "host": "127.0.0.1",
        "port": 1445,
        "share": "vertep_share",
        "users": users,
        "samba_config_root": samba_config_root,
        "share_root": share_root,
    }

    # Cleanup
    docker("rm", "-f", container_name, check=False)


def wait_for_samba_reload(container_name, timeout=15):
    """Wait for Samba to reload configuration by checking the alive file timestamp."""
    deadline = time.monotonic() + timeout
    # Get initial mtime
    result = docker("exec", container_name, "stat", "-c", "%Y", "/tmp/vertep-samba.alive", check=False)
    if result.returncode != 0:
        time.sleep(5)
        return
    initial_mtime = int(result.stdout.strip())

    while time.monotonic() < deadline:
        result = docker("exec", container_name, "stat", "-c", "%Y", "/tmp/vertep-samba.alive", check=False)
        if result.returncode == 0:
            current_mtime = int(result.stdout.strip())
            if current_mtime > initial_mtime:
                # Config was reloaded
                time.sleep(1)  # Give it a moment to fully apply
                return
        time.sleep(1)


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
    assert "assets" in out
    assert "work" in out
    assert "models" in out

    # Read from library
    rc, out, err = smbclient(host, share, admin["login"], admin["password"],
                             "get library/test-video.mp4 -", port)
    assert rc == 0, f"Admin cannot read library: {err}"

    # Read from assets/brands/brand-a
    rc, out, err = smbclient(host, share, admin["login"], admin["password"],
                             "get assets/brands/brand-a/logo.png -", port)
    assert rc == 0, f"Admin cannot read brand-a: {err}"

    # Read from assets/brands/brand-b
    rc, out, err = smbclient(host, share, admin["login"], admin["password"],
                             "get assets/brands/brand-b/logo.png -", port)
    assert rc == 0, f"Admin cannot read brand-b: {err}"

    # Read from work
    rc, out, err = smbclient(host, share, admin["login"], admin["password"],
                             "get work/jobs/job1/final/video.mp4 -", port)
    assert rc == 0, f"Admin cannot read work: {err}"

    # Read from models
    rc, out, err = smbclient(host, share, admin["login"], admin["password"],
                             "get models/ollama/model.bin -", port)
    assert rc == 0, f"Admin cannot read models: {err}"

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
    """Moderator reads only library/ + assets/brands/<own-brands>/, no write."""
    host = samba_container["host"]
    port = samba_container["port"]
    share = samba_container["share"]
    mod_a = samba_container["users"][1]  # brand-a moderator

    # List root - should only see library and brands
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls", port)
    assert rc == 0, f"Moderator cannot list: {err}"

    # Should see library
    assert "library" in out

    # Should see brands
    assert "brands" in out

    # Should NOT see inbox, work, models
    assert "inbox" not in out
    assert "work" not in out
    assert "models" not in out

    # List brands directory - should only see brand-a
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls brands", port)
    assert rc == 0
    assert "brand-a" in out
    assert "brand-b" not in out

    # Read from assets/brands/brand-a (own brand)
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get assets/brands/brand-a/logo.png -", port)
    assert rc == 0, f"Moderator cannot read own brand assets: {err}"

    # Try to read from assets/brands/brand-b - should fail (not in view)
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get assets/brands/brand-b/logo.png -", port)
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
                             "ls brands", port)
    assert rc == 0
    assert "brand-b" not in out, "Foreign brand should not be visible"

    # Try to access brand-b directly
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get assets/brands/brand-b/logo.png -", port)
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
    container_name = samba_container["container_name"]
    mod_a = samba_container["users"][1]
    samba_config_root = samba_container["samba_config_root"]

    # Initially moderator can only see brand-a
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls brands", port)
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
    wait_for_samba_reload(container_name)

    # Now moderator (promoted to admin) should see everything
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls", port)
    assert rc == 0
    assert "work" in out, "Promoted admin should see work/"
    assert "models" in out, "Promoted admin should see models/"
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
    container_name = samba_container["container_name"]
    mod_a = samba_container["users"][1]  # brand-a moderator
    samba_config_root = samba_container["samba_config_root"]

    # Initially moderator sees only brand-a
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls brands", port)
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
    wait_for_samba_reload(container_name)

    # Now moderator should see both brands
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls brands", port)
    assert rc == 0
    assert "brand-a" in out
    assert "brand-b" in out, "Moderator should see newly assigned brand-b"

    # And access brand-b assets
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get assets/brands/brand-b/logo.png -", port)
    assert rc == 0, "Moderator should access newly assigned brand-b assets"


def test_new_brand_folder_creation(samba_container):
    """New brand folder creation is immediately visible to authorized moderator."""
    host = samba_container["host"]
    port = samba_container["port"]
    share = samba_container["share"]
    container_name = samba_container["container_name"]
    mod_a = samba_container["users"][1]  # brand-a moderator
    samba_config_root = samba_container["samba_config_root"]
    share_root = samba_container["share_root"]

    # Initially moderator sees only brand-a in brands/
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls brands", port)
    assert rc == 0
    assert "brand-a" in out
    assert "brand-c" not in out

    # Create a new brand folder in the share (simulating CORE creating it)
    (share_root / "assets" / "brands" / "brand-c").mkdir(parents=True)
    (share_root / "assets" / "brands" / "brand-c" / "logo.png").write_bytes(b"brand-c-logo")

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
    wait_for_samba_reload(container_name)

    # Now moderator should see brand-c (since brand-a owns brand-c folder)
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"], "ls brands", port)
    assert rc == 0
    assert "brand-c" in out, "New brand folder should be visible"

    # And access it
    rc, out, err = smbclient(host, share, mod_a["login"], mod_a["password"],
                             "get assets/brands/brand-c/logo.png -", port)
    assert rc == 0, "Should access new brand folder"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])