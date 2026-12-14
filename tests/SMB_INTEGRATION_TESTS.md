# SMB Integration Tests

This directory contains comprehensive SMB integration tests for the Vertep project's Samba share (`/vertep_share`).

## Test Files

| File | Purpose |
|------|---------|
| `test_smb_integration.py` | Main integration test using Docker + smbclient |
| `test_smb_view_generation.py` | Unit tests for view generation logic |
| `docker-compose.smb-test.yml` | Docker Compose for containerized test execution |
| `Dockerfile.smb-client` | Test client container with smbclient |
| `smb_test_scripts/run_tests.sh` | Bash test script for containerized execution |
| `smb_test_scripts/README.md` | Documentation for test scripts |

## Test Coverage

The tests verify the role-based permission matrix per owner decisions (04.12.2026, 12.12.2026):

### 1. Admin Access
- ✅ Reads entire share tree (library, inbox, assets, work, models)
- ✅ Writes to inbox/
- ⚠️ Current implementation: Admin users (via `admin users` in smb.conf) can write everywhere
- Note: The requirement says "writes only inbox/" but the current Samba config gives admins full write access via `admin users` + `write list`

### 2. Moderator Access
- ✅ Reads only library/ + assets/brands/<own-brands>/
- ✅ No write access anywhere (read-only share, not in admin users list)
- ✅ Cannot see inbox/, work/, models/
- ✅ Cannot see foreign brand folders

### 3. Deny Rules
- ✅ Foreign brands not visible/accessible
- ✅ work/ not visible to moderators
- ✅ models/ not visible to moderators
- ✅ .vertep/ hidden via `veto files` for everyone
- ✅ Anonymous access denied (`map to guest = Never`, `restrict anonymous = 2`)
- ✅ Invalid credentials denied

### 4. Dynamic Access Updates
- ✅ Role change (moderator → admin) updates view after config reload
- ✅ Brand assignment change updates view after config reload
- ✅ New brand folder creation visible to authorized moderator after config reload

## Running the Tests

### Prerequisites

- Docker daemon running
- `smbclient` installed (for pytest version)
- Or: Docker Compose (for fully containerized version)

### Option 1: Pytest (Recommended for CI)

```bash
cd /home/vertep/projects/vertep

# Run with auto-skip if dependencies missing
python -m pytest tests/test_smb_integration.py -v

# Run with fail-if-missing (for CI)
VERTEP_REQUIRE_SMB_INTEGRATION_TESTS=1 python -m pytest tests/test_smb_integration.py -v

# Run unit tests (no Docker required)
python -m pytest tests/test_smb_view_generation.py -v
```

### Option 2: Docker Compose (Fully Containerized)

```bash
cd /home/vertep/projects/vertep
docker compose -f tests/docker-compose.smb-test.yml up --build --abort-on-container-exit
```

This builds:
1. Samba test image (from `docker/samba/Dockerfile`)
2. SMB client test image (from `tests/Dockerfile.smb-client`)
3. Runs the bash test script in the client container

### Option 3: On Vertep Test Stands

```bash
# On vertep-stand or vertep-lab
ssh vertep-stand "cd /home/vertep/projects/vertep && python -m pytest tests/test_smb_integration.py -v"
```

## Test Users

The tests create three test users:

| Login | Password | Role | Brands | Unix Account | UID |
|-------|----------|------|--------|--------------|-----|
| admin@vertep | AdminPass123 | admin | - | vts20000 | 20000 |
| mod-brand-a@vertep | ModPass123 | moderator | brand-a | vts20001 | 20001 |
| mod-brand-b@vertep | ModPass456 | moderator | brand-b | vts20002 | 20002 |

## Share Layout

The test creates a standard Vertep share layout:

```
/share/
├── library/
│   └── test-video.mp4
├── inbox/
│   └── incoming.txt
├── assets/
│   └── brands/
│       ├── brand-a/
│       │   └── logo.png
│       └── brand-b/
│           └── logo.png
├── work/
│   └── jobs/
│       └── job1/
│           └── final/
│               └── video.mp4
├── models/
│   └── ollama/
│       └── model.bin
└── .vertep/
    ├── tmp/
    └── secret.txt
```

## Configuration Files

The Samba container reads configuration from `/data/config/samba/` (mounted read-only):

| File | Purpose |
|------|---------|
| `settings.json` | `{"enabled": true}` |
| `smbpasswd` | NT hashes for user passwords |
| `usermap` | Maps unix accounts to Web UI logins |
| `views` | Per-user view definitions (`unix link target`) |
| `brand-folders.json` | Maps brand_ids to folder names |

## Dynamic Updates

The Samba entrypoint watches for config changes (every 5 seconds) and:
1. Regenerates views from `views` file
2. Rebuilds user accounts from `smbpasswd` + `usermap`
3. Restarts `smbd` with new configuration

Tests verify this by:
1. Modifying config files on the host
2. Waiting for the alive file timestamp to update
3. Verifying new permissions are effective

## Known Issues / Discrepancies

1. **Admin write access**: Current implementation gives admins full write access via `admin users` + `write list` in smb.conf. The requirement says "writes only inbox/" but this would require a different Samba configuration (e.g., per-share write lists).

2. **View generation timing**: The 5-second watch loop means dynamic updates have up to 5 seconds delay.

3. **Brand folder mapping**: The `brand-folders.json` maps brand_ids to folder names. A brand can have multiple folder names (for renamed brands).

## Extending the Tests

To add new test cases:

1. Add test functions to `test_smb_integration.py` using the `samba_container` fixture
2. Add unit tests to `test_smb_view_generation.py` for view logic
3. Update `run_tests.sh` for containerized execution

## Troubleshooting

### Samba container doesn't start
```bash
docker logs vertep-smb-test
# Check /tmp/vertep-samba.alive exists
```

### smbclient connection refused
```bash
# Check port mapping
docker port vertep-smb-test 445
# Test connectivity
smbclient -L //127.0.0.1 -p 1445
```

### Permission denied errors
```bash
# Check config file permissions (must be 0600 for secrets)
docker exec vertep-smb-test ls -la /data/config/samba/
```

### Views not updating
```bash
# Check watch loop
docker exec vertep-smb-test cat /tmp/vertep-samba.alive
# Force reload by touching config files
touch /path/to/config/samba/views
```