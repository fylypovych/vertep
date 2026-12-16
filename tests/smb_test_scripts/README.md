# SMB Integration Tests

This directory contains scripts for running SMB integration tests against a Samba container.

## Running the Tests

### Option 1: Using pytest (recommended)

```bash
# From the project root
cd /home/vertep/projects/vertep
python -m pytest tests/test_smb_integration.py -v
```

This requires:
- Docker daemon running
- `smbclient` installed on the host

Set `VERTEP_REQUIRE_SMB_INTEGRATION_TESTS=1` to fail instead of skip when dependencies are missing.

The pytest matrix is the acceptance path. It creates unique temporary containers,
configuration and shares, binds SMB to an ephemeral loopback port, and never needs
real shares or credentials. The older Compose/shell smoke helper does not exercise
role and brand updates and is not acceptance evidence.

## Test Coverage

The tests verify the role-based permission matrix:

1. **Admin** - Reads and writes allowed share folders (including inbox/ and library/)
2. **Moderator** - Reads only own library/ folders + brands/<own-brands>/ (projection of assets/brands/), no write
3. **Deny** - Foreign brands, work/, models/, .vertep/, anonymous access
4. **Dynamic updates** - Role changes, brand assignment changes, new brand folders

## Test Users

| Login | Password | Role | Brands |
|-------|----------|------|--------|
| admin@vertep | AdminPass123 | admin | - |
| mod-brand-a@vertep | ModPass123 | moderator | brand-a |
| mod-brand-b@vertep | ModPass456 | moderator | brand-b |

## Configuration

The Samba container reads configuration from `/data/config/samba/`:
- `settings.json` - `{"enabled": true}`
- `smbpasswd` - NT hashes for user passwords
- `usermap` - Maps unix accounts to Web UI logins
- `views` - Per-user view definitions
- `brand-folders.json` - Maps brand_ids to folder names

The test fixture generates these files dynamically.