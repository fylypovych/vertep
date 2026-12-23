#!/bin/bash
# SMB Integration Test Runner
# This script runs inside the smb-client container and tests the Samba share

set -euo pipefail

SMB_HOST="${SMB_HOST:-samba}"
SMB_PORT="${SMB_PORT:-445}"
SMB_SHARE="${SMB_SHARE:-vertep_share}"

# Test users (matching the test fixture)
ADMIN_USER="admin@vertep"
ADMIN_PASS="AdminPass123"
MOD_A_USER="mod-brand-a@vertep"
MOD_A_PASS="ModPass123"
MOD_B_USER="mod-brand-b@vertep"
MOD_B_PASS="ModPass456"

smbclient_cmd() {
    local user="$1"
    local pass="$2"
    local cmd="$3"
    smbclient "//${SMB_HOST}/${SMB_SHARE}" -U "${user}%${pass}" -p "${SMB_PORT}" -c "${cmd}"
}

echo "=== SMB Integration Tests ==="
echo "Host: ${SMB_HOST}:${SMB_PORT}"
echo "Share: ${SMB_SHARE}"
echo

# Test 1: Admin reads entire share
echo "Test 1: Admin reads entire share"
smbclient_cmd "${ADMIN_USER}" "${ADMIN_PASS}" "ls" | grep -q "library" && echo "  PASS: library visible" || { echo "  FAIL: library not visible"; exit 1; }
smbclient_cmd "${ADMIN_USER}" "${ADMIN_PASS}" "ls" | grep -q "inbox" && echo "  PASS: inbox visible" || { echo "  FAIL: inbox not visible"; exit 1; }
smbclient_cmd "${ADMIN_USER}" "${ADMIN_PASS}" "ls" | grep -q "knowledge" && echo "  PASS: knowledge visible" || { echo "  FAIL: knowledge not visible"; exit 1; }
smbclient_cmd "${ADMIN_USER}" "${ADMIN_PASS}" "ls" | grep -q "tmp_work" && echo "  PASS: tmp_work visible" || { echo "  FAIL: tmp_work not visible"; exit 1; }
smbclient_cmd "${ADMIN_USER}" "${ADMIN_PASS}" "ls" | grep -q "ai" && echo "  PASS: ai visible" || { echo "  FAIL: ai not visible"; exit 1; }

# Test 2: Admin writes to inbox
echo "Test 2: Admin writes to inbox"
echo "admin-write-test" > /tmp/admin-write.txt
smbclient_cmd "${ADMIN_USER}" "${ADMIN_PASS}" "put /tmp/admin-write.txt inbox/test-write.txt" && echo "  PASS: write to inbox succeeded" || { echo "  FAIL: write to inbox failed"; exit 1; }
smbclient_cmd "${ADMIN_USER}" "${ADMIN_PASS}" "get inbox/test-write.txt -" | grep -q "admin-write-test" && echo "  PASS: file content verified" || { echo "  FAIL: file content mismatch"; exit 1; }

# Test 3: Moderator reads only own brands
echo "Test 3: Moderator reads only own brands"
smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls" | grep -q "library" && echo "  PASS: library visible" || { echo "  FAIL: library not visible"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls" | grep -q "brands" && echo "  PASS: brands hidden" || { echo "  FAIL: brands visible"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls" | grep -q "inbox" && echo "  PASS: inbox hidden" || { echo "  FAIL: inbox should be hidden"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls" | grep -q "work" && echo "  PASS: work hidden" || { echo "  FAIL: work should be hidden"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls" | grep -q "models" && echo "  PASS: models hidden" || { echo "  FAIL: models should be hidden"; exit 1; }

smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls library" | grep -q "brand-a" && echo "  PASS: brand-a visible" || { echo "  FAIL: brand-a not visible"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls library" | grep -q "brand-b" && echo "  PASS: brand-b hidden" || { echo "  FAIL: brand-b should be hidden"; exit 1; }

smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "get library/brand-a/test-video.mp4 -" >/dev/null && echo "  PASS: can read own brand assets" || { echo "  FAIL: cannot read own brand assets"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "get library/brand-b/test-video.mp4 -" >/dev/null 2>&1 && echo "  PASS: cannot read foreign brand" || { echo "  FAIL: should not read foreign brand"; exit 1; }

# Test 4: Moderator cannot write
echo "Test 4: Moderator cannot write"
echo "mod-write" > /tmp/mod-write.txt
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "put /tmp/mod-write.txt inbox/mod-write.txt" >/dev/null 2>&1 && echo "  PASS: cannot write to inbox" || { echo "  FAIL: should not write to inbox"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "put /tmp/mod-write.txt library/mod-write.txt" >/dev/null 2>&1 && echo "  PASS: cannot write to library" || { echo "  FAIL: should not write to library"; exit 1; }

# Test 5: Deny foreign brands, work, models, .vertep, anonymous
echo "Test 5: Deny access"
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "get library/brand-b/test-video.mp4 -" >/dev/null 2>&1 && echo "  PASS: foreign brand denied" || { echo "  FAIL: foreign brand should be denied"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls work" >/dev/null 2>&1 && echo "  PASS: work denied" || { echo "  FAIL: work should be denied"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls models" >/dev/null 2>&1 && echo "  PASS: models denied" || { echo "  FAIL: models should be denied"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "${MOD_A_PASS}" "ls .vertep" >/dev/null 2>&1 && echo "  PASS: .vertep hidden" || { echo "  FAIL: .vertep should be hidden"; exit 1; }
! smbclient_cmd "guest" "" "ls" >/dev/null 2>&1 && echo "  PASS: anonymous denied" || { echo "  FAIL: anonymous should be denied"; exit 1; }
! smbclient_cmd "${MOD_A_USER}" "wrongpassword" "ls" >/dev/null 2>&1 && echo "  PASS: invalid creds denied" || { echo "  FAIL: invalid creds should be denied"; exit 1; }

# Test 6: Dynamic access on role change (requires config reload)
# This test would need the config to be updated and Samba to reload
# For now, we skip this in the bash script version

echo
echo "=== All Tests Passed ==="