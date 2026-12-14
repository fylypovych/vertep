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

### Option 2: Using Docker Compose

```bash
# From the project root
docker compose -f tests/docker-compose.smb-test.yml up --build --abort-on-container-exit
```

This runs everything in containers (no host dependencies except Docker).

### Option 3: Manual testing with smbclient

```bash
# Start the Samba container manually
docker build -f docker/samba/Dockerfile -t vertep-samba-test .
docker run -d --name vertep-smb-test \
  -p 1445:445 \
  -v /path/to/share:/share \
  -v /path/to/config:/data/config \
  -e SMB_HOSTS_ALLOW=0.0.0.0/0 \
  vertep-samba-test

# Test with smbclient
smbclient //127.0.0.1/vertep_share -U "admin@vertep%AdminPass123" -p 1445 -c "ls"
```

## Test Coverage

The tests verify the role-based permission matrix:

1. **Admin** - Reads entire share, writes to inbox/
2. **Moderator** - Reads only library/ + assets/brands/<own-brands>/, no write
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