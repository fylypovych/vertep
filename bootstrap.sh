#!/usr/bin/env bash
# Vertep appliance bootstrap for Ubuntu Server 24.04 / 26.04 hosts.
# The whole script is one brace group: `curl … | bash` reads it from stdin, and bash must
# parse it completely before anything runs, or a command that reads stdin (docker compose
# exec during the backup) swallows the rest of the script and bootstrap stops silently.
{
set -Eeuo pipefail
umask 077

DOWNLOAD_ORIGIN=${VERTEP_DOWNLOAD_ORIGIN:-https://api.github.com/repos/fylypovych/vertep/releases/latest}
INSTALL_ROOT=${VERTEP_INSTALL_ROOT:-/opt/vertep}
NODE_ROLE=unassigned
CORE_URL=${VERTEP_CORE_URL:-}
REGISTRATION_TOKEN=${VERTEP_NODE_TOKEN:-}
BOOTSTRAP_SERVICES=(proxy web-ui core license-manager dispatcher scheduler certificate-manager migrate postgres redis update-agent)
MIN_RAM_MB=${VERTEP_MIN_RAM_MB:-4096}
MIN_DISK_MB=${VERTEP_MIN_DISK_MB:-20480}
select_host_platform(){
  [[ ${ID:-} == ubuntu ]] || fail "Ubuntu Server 24.04 or 26.04 LTS is required"
  case "${VERSION_ID:-}" in
    24.04)
      DOCKER_APT_VERSION='29.1.3-0ubuntu3~24.04.2'
      COMPOSE_APT_VERSION='2.40.3+ds1-0ubuntu1~24.04.1'
      ;;
    26.04)
      DOCKER_APT_VERSION='29.1.3-0ubuntu4.1'
      COMPOSE_APT_VERSION='2.40.3+ds1-0ubuntu1'
      ;;
    *) fail "Ubuntu Server 24.04 or 26.04 LTS is required" ;;
  esac
}

# Rollback state for an already installed system (see snapshot_installed_system).
snapshot_taken=false
bootstrap_mutated=false
rolling_back=false
rollback_after_failure(){
  # Only after the new release was activated: before that the system is unchanged and
  # `vertep rollback` would wrongly step back one more release.
  [[ $bootstrap_mutated == true && $snapshot_taken == true && $rolling_back == false ]] || return 0
  rolling_back=true
  printf 'VERTEP: bootstrap failed; restoring the previous release\n' >&2
  "$INSTALL_ROOT/scripts/vertep" rollback >&2 \
    || printf 'VERTEP: automatic rollback failed; run: sudo vertep rollback\n' >&2
  systemctl start vertep-update.path vertep-update.timer vertep-deployment.path \
    vertep-watchdog.timer >/dev/null 2>&1 || true
}
fail(){ printf 'VERTEP: %s\n' "$*" >&2; rollback_after_failure; exit 1; }
progress(){ printf '\n==> %s\n' "$*"; }
select_runtime_health_contract(){
  # The published signed payload may predate this bootstrap checkout. Only
  # install the observer when that runtime actually declares its contract.
  host_health_units=()
  runtime_health_path=/api/health
  if grep -q 'HOST_HEALTH_OBSERVATION:' "$INSTALL_ROOT/docker-compose.yml"; then
    jq -e '.files as $files | all(["vertep-host-health.service", "vertep-host-health.timer",
                "scripts/host-health.py", "core/health_observation.py"][];
                . as $name | ($files[$name].sha256 | type == "string"))' "$manifest_tmp" >/dev/null \
      || fail "signed runtime declares host health but its observer contract is incomplete"
    host_health_units=(vertep-host-health.service vertep-host-health.timer)
    runtime_health_path=/api/health/ready
  elif grep -q '/api/health/ready' "$INSTALL_ROOT/docker-compose.yml"; then
    runtime_health_path=/api/health/ready
  fi
}
[[ ${EUID:-$(id -u)} -eq 0 ]] || fail "run bootstrap as root (curl … | sudo bash)"

# First step: what this host runs. An installed product is updated as it is; only a
# first installation asks whether to install Vertep or the Vertep laboratory (LAB,
# a separate VM, AGENTS.md §4.6). VERTEP_INSTALL_TARGET=vertep|lab answers without a
# terminal; with neither, automation keeps installing Vertep as before.
run_lab_bootstrap(){
  local releases_api=${VERTEP_LAB_RELEASES_API:-https://api.github.com/repos/fylypovych/vertep/releases/latest}
  local release_base=${VERTEP_LAB_RELEASE_BASE:-https://github.com/fylypovych/vertep/releases/download}
  local tag verify_dir script manifest_file canonical_file sig_file pub_file expected_sha actual_sha status
  tag=${VERTEP_LAB_REF:-$(curl -fsS --connect-timeout 10 --retry 3 --retry-delay 5 "$releases_api" \
    | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n1)}
  [[ -n $tag ]] || fail "could not determine the release for the Vertep laboratory"
  verify_dir=$(mktemp -d)
  script="$verify_dir/bootstrap-lab.sh"
  manifest_file="$verify_dir/manifest-$tag.json"
  canonical_file="$verify_dir/manifest.canonical"
  sig_file="$verify_dir/manifest.sig"
  pub_file="$verify_dir/public.pem"
  curl -fsSL --connect-timeout 10 --retry 3 --retry-delay 5 \
    "${VERTEP_LAB_BOOTSTRAP_BASE:-https://raw.githubusercontent.com/fylypovych/vertep}/$tag/bootstrap-lab.sh" \
    -o "$script" || { rm -rf "$verify_dir"; fail "could not download bootstrap-lab.sh for release $tag"; }
  curl -fsSL --connect-timeout 10 --retry 3 --retry-delay 5 \
    "$release_base/$tag/manifest-$tag.json" \
    -o "$manifest_file" || { rm -rf "$verify_dir"; fail "could not download signed manifest for release $tag"; }
  if [[ -n ${VERTEP_BOOTSTRAP_PUBLIC_KEY:-} && -f ${VERTEP_BOOTSTRAP_PUBLIC_KEY:-} ]]; then
    cat "$VERTEP_BOOTSTRAP_PUBLIC_KEY" > "$pub_file"
  else
    cat > "$pub_file" <<'LAB_MANIFEST_PUBLIC_KEY'
-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAuCVLrHiR6yVAY+tTf1oK
ggwyZO5kuH7HMUxElIPdLlfuLkj5Q9WA1CdyjZLvIvKVxUMIPxYu7om7fnmRk+LF
o7h926Wq00rSri0elYSqoZ7i8bXYrD7/fH9/TDRVQVKa8qJ7yDI7bYeg7MZGd1Bn
U0u2/bUT16qaPOSwaCYgthFyMDMUPMLokxypuk0cvhr6g0LLXD2TUGALA1D/btu5
TozgX3rjAw9Tan990XefC1LT3krScRBG7GMv4ALfq2N1AQbbyfnjkQf5a6TsF61E
4nMjZmO0RcNky8n/tG7KqmWz+w2WpwHlriuTJPJxEU4unZb1pSmFQB8VGEaxACRe
AKd7AJOENZ4XbwIjme/zfRhHAvVrxGBHp681he1kwO60+vHu3zIm2GCVvDI/JP7F
jKMVLW+e77/nGMhEXv6K5X8S8eK8JO1m02oT7GlpH13IMLbsPZbcqPpJKNM68XmQ
yuC2ZNHe3ikH7JOa+xbEBQe/Q3e0o1fxSBdI8JwnFL7BAgMBAAE=
-----END PUBLIC KEY-----
LAB_MANIFEST_PUBLIC_KEY
  fi
  expected_sha=$(python3 -I - "$manifest_file" "$canonical_file" "$sig_file" "$tag" <<'PY'
import base64, json, re, sys
manifest_path, canonical_path, sig_path, expected_tag = sys.argv[1:]
manifest = json.load(open(manifest_path, encoding="utf-8"))
if manifest.get("version") != expected_tag:
    raise SystemExit(1)
encoded = manifest.pop("signature", None)
if not isinstance(encoded, str):
    raise SystemExit(1)
sha = ((manifest.get("files") or {}).get("bootstrap-lab.sh") or {}).get("sha256", "")
if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
    raise SystemExit(1)
open(canonical_path, "wb").write(json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
open(sig_path, "wb").write(base64.b64decode(encoded, validate=True))
print(sha)
PY
  ) || { rm -rf "$verify_dir"; fail "signed manifest is invalid for release $tag"; }
  openssl dgst -sha256 -verify "$pub_file" -signature "$sig_file" "$canonical_file" >/dev/null 2>&1 \
    || { rm -rf "$verify_dir"; fail "runtime manifest signature verification failed for release $tag"; }
  actual_sha=$(sha256sum "$script" | awk '{print $1}')
  [[ -n $actual_sha && $actual_sha == "$expected_sha" ]] \
    || { rm -rf "$verify_dir"; fail "bootstrap-lab.sh checksum verification failed for release $tag"; }
  progress "Vertep laboratory $tag"
  VERTEP_LAB_REF=$tag bash "$script"
  status=$?
  rm -rf "$verify_dir"
  exit "$status"
}
select_install_target(){
  local lab_root=${VERTEP_LAB_ROOT:-/opt/vertep-lab} target=${VERTEP_INSTALL_TARGET:-} answer
  if [[ -f "$INSTALL_ROOT/.env" || -f "$INSTALL_ROOT/docker-compose.yml" ]]; then
    [[ -z $target || $target == vertep ]] \
      || fail "Vertep is installed in $INSTALL_ROOT; install the laboratory on a separate VM; no changes made"
    return 0
  fi
  if [[ -f "$lab_root/lab.env" || -d "$lab_root/src/.git" ]]; then
    [[ -z $target || $target == lab ]] \
      || fail "the Vertep laboratory is installed in $lab_root; install Vertep on a separate VM; no changes made"
    run_lab_bootstrap
  fi
  if [[ -z $target ]]; then
    if { exec 3</dev/tty; } 2>/dev/null; then
      printf '\nЩо встановити на цей сервер?\n  1) Vertep\n  2) Лабораторія Vertep (LAB, окрема VM)\n'
      read -r -p "Ваш вибір [1-2, типово 1]: " answer <&3 || answer=""
      exec 3<&-
      case $answer in
        ""|1|vertep) target=vertep ;;
        2|lab) target=lab ;;
        *) fail "unknown choice '$answer'; no changes made" ;;
      esac
    else
      target=vertep
    fi
  fi
  case $target in
    vertep) return 0 ;;
    lab) run_lab_bootstrap ;;
    *) fail "VERTEP_INSTALL_TARGET must be 'vertep' or 'lab'; no changes made" ;;
  esac
}
select_install_target
# Capability gate MUST precede stopping services, package installation or writes.
# Bootstrap owns systemd lifecycle; a container with an executable systemctl
# but no running manager is not a supported bootstrap host.
service_manager=${VERTEP_SERVICE_MANAGER:-auto}
[[ $service_manager == auto || $service_manager == systemd ]] \
  || fail "unsupported service manager: $service_manager; bootstrap requires active systemd"
command -v systemctl >/dev/null \
  && systemctl show --property=Version --value >/dev/null 2>&1 \
  || fail "active systemd is unavailable; no changes made. Use the signed Compose runtime with an external host supervisor (docs/runtime-readiness.md)"
existing_runtime=false
if command -v docker >/dev/null 2>&1; then
  docker info >/dev/null 2>&1 || fail "Docker is installed but its daemon is unavailable; no changes made"
  docker compose version --short >/dev/null 2>&1 \
    || fail "Docker Compose v2 is unavailable; repair the existing runtime before bootstrap"
  docker_server_version=$(docker version --format '{{.Server.Version}}')
  compose_version=$(docker compose version --short)
  [[ ${docker_server_version%%.*} =~ ^[0-9]+$ && ${docker_server_version%%.*} -ge 24 ]] \
    || fail "Docker runtime is too old; minimum required is 24.0; no changes made"
  [[ ${compose_version#v} == 2.* ]] || fail "Docker Compose v2 is required; no changes made"
  existing_runtime=true
fi
. /etc/os-release
select_host_platform
arch=$(dpkg --print-architecture)
[[ $arch == amd64 || $arch == arm64 ]] || fail "unsupported CPU architecture: $arch"
ram_mb=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
disk_path=$INSTALL_ROOT
while [[ ! -e $disk_path ]]; do
  disk_path=$(dirname -- "$disk_path")
done
disk_mb=$(df -Pm -- "$disk_path" | awk 'NR==2{print $4}') \
  || fail "cannot check free disk for $INSTALL_ROOT on $disk_path"
[[ $disk_mb =~ ^[0-9]+$ ]] || fail "cannot determine free disk for $INSTALL_ROOT on $disk_path"
(( ram_mb >= MIN_RAM_MB )) || fail "at least ${MIN_RAM_MB} MB RAM is required (found ${ram_mb})"
(( disk_mb >= MIN_DISK_MB )) || fail "at least ${MIN_DISK_MB} MiB free disk is required for $INSTALL_ROOT (found ${disk_mb} MiB on $disk_path, need $((MIN_DISK_MB - disk_mb)) MiB more)"
# One request serves both the reachability probe and the release resolution below:
# the unauthenticated GitHub API allows only 60 requests/hour per IP address.
release_probe=$(curl -fsS --connect-timeout 10 --retry 3 --retry-delay 5 "$DOWNLOAD_ORIGIN") \
  || fail "Vertep release service is unreachable or no release is published"
download_host=${DOWNLOAD_ORIGIN#*://}; download_host=${download_host%%/*}
getent ahosts "$download_host" | head -1 >/dev/null 2>&1 \
  || fail "DNS cannot resolve the Vertep repository"
if command -v timedatectl >/dev/null && [[ $(timedatectl show -p NTPSynchronized --value 2>/dev/null) != yes ]]; then
  fail "system clock is not synchronized; configure NTP before installing signed releases"
fi
if command -v ss >/dev/null && ss -H -ltn 'sport = :8443' | grep -q .; then
  vertep_proxy_running=false
  if command -v docker >/dev/null 2>&1 \
      && docker ps --filter label=com.docker.compose.project=vertep \
           --filter label=com.docker.compose.service=proxy --format '{{.ID}}' | grep -q .; then
    vertep_proxy_running=true
  fi
  [[ -f "$INSTALL_ROOT/.env" && $vertep_proxy_running == true ]] \
    || fail "TCP port 8443 is already in use"
fi
filesystem=$(findmnt -n -o FSTYPE /opt 2>/dev/null || findmnt -n -o FSTYPE /)
[[ $filesystem =~ ^(ext4|xfs|btrfs|zfs)$ ]] || fail "unsupported /opt filesystem: $filesystem"
# The bundled ROCm 6.4.1 installer targets Noble only. Refuse before mutation
# rather than configure a foreign-distribution repository on Resolute.
if [[ $VERSION_ID == 26.04 && $existing_runtime == false && -c /dev/kfd && -d /dev/dri ]] \
    && { grep -qix '0x1002' /sys/bus/pci/devices/*/vendor 2>/dev/null || lspci 2>/dev/null | grep -Ei 'vga|3d|display' | grep -Eqiw 'AMD|ATI'; }; then
  fail "Automatic AMD ROCm installation on Ubuntu 26.04 is not qualified; configure a compatible Docker/ROCm runtime first; no changes made"
fi

# A reinstall reuses retained config and data only after a finished removal.
[[ ! -e "$INSTALL_ROOT/config/removal-in-progress.json" ]] \
  || fail "Vertep removal is unfinished for $INSTALL_ROOT; resume it with 'sudo vertep remove --resume' or the saved executor in /var/lib/vertep-remove before reinstalling; no changes made"

# Only a fully supported host may quiesce the existing installation.
for trigger in vertep-update.path vertep-update.timer vertep-deployment.path vertep-watchdog.timer; do
  systemctl stop "$trigger" >/dev/null 2>&1 || true
done
for executor in vertep-update.service vertep-deployment.service vertep-watchdog.service vertep-startup-recovery.service; do
  executor_state=$(systemctl show -p ActiveState --value "$executor" 2>/dev/null || true)
  case "$executor_state" in
    active|activating|deactivating)
      fail "$executor is currently active; wait for it to finish before running bootstrap" ;;
  esac
done

progress "Detecting hardware"
gpu_vendor=none; gpu_name="GPU not found"; gpu_vram_mb=0; driver=unavailable; cuda=unavailable
# Hyper-V GPU-P (GPU-PV) shows the GPU as a Microsoft PCI device (0x1414) behind /dev/dxg
# (dxgkrnl); the NVIDIA user-mode driver comes from the host in /usr/lib/wsl/lib.
[[ -c /dev/dxg && -x /usr/lib/wsl/lib/nvidia-smi ]] && { PATH=$PATH:/usr/lib/wsl/lib; [[ -e /usr/local/bin/nvidia-smi ]] || ln -sf /usr/lib/wsl/lib/nvidia-smi /usr/local/bin/nvidia-smi; }
# The NVIDIA Container Toolkit mounts nvidia-smi from the driver store into containers;
# host driver files copied by hand keep 0644 there, and the Worker then sees no GPU.
if [[ -c /dev/dxg ]]; then
  for tool in /usr/lib/wsl/drivers/*/nvidia-smi; do
    if [[ -f $tool ]]; then chmod 0755 "$tool"; fi
  done
fi
if grep -qix '0x10de' /sys/bus/pci/devices/*/vendor 2>/dev/null || lspci 2>/dev/null | grep -qi nvidia \
    || { [[ -c /dev/dxg ]] && nvidia-smi -L 2>/dev/null | grep -q NVIDIA; }; then
  gpu_vendor=nvidia
  if command -v nvidia-smi >/dev/null; then
    IFS=, read -r gpu_name gpu_vram_mb driver < <(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits | head -1)
    cuda=$(nvidia-smi | sed -En 's/.*CUDA (UMD )?Version: ([^ ]*).*/\2/p' | head -1); cuda=${cuda:-unavailable}
  else gpu_name="NVIDIA GPU (driver pending)"; fi
elif grep -qix '0x1002' /sys/bus/pci/devices/*/vendor 2>/dev/null || lspci 2>/dev/null | grep -Ei 'vga|3d|display' | grep -Eqiw 'AMD|ATI'; then gpu_vendor=amd; gpu_name="AMD GPU"; fi

progress "Installing container runtime"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg openssl jq pciutils python3-psycopg python3-cryptography
if [[ $existing_runtime == false ]]; then
  apt-get install -y -qq docker.io=$DOCKER_APT_VERSION docker-compose-v2=$COMPOSE_APT_VERSION
  systemctl enable --now docker
fi
verify_container_runtime() {
  local expected_docker_version expected_compose_version
  docker_client_version=$(docker version --format '{{.Client.Version}}' 2>/dev/null) \
    || fail "Docker Client version could not be determined"
  docker_server_version=$(docker version --format '{{.Server.Version}}' 2>/dev/null) \
    || fail "Docker Server version could not be determined"
  compose_version=$(docker compose version --short 2>/dev/null) \
    || fail "Docker Compose version could not be determined"
  compose_version=${compose_version#v}
  # Ubuntu's docker-compose-v2 reports its full package version; the exact
  # package pin is verified separately with dpkg-query below.
  compose_version=${compose_version%%+*}

  expected_docker_version=${DOCKER_APT_VERSION%%-*}
  expected_compose_version=${COMPOSE_APT_VERSION%%+*}
  [[ $existing_runtime == true || "$docker_client_version" == "$expected_docker_version" ]] \
    || fail "Docker Client version mismatch: expected $expected_docker_version, got $docker_client_version"
  [[ $existing_runtime == true || "$docker_server_version" == "$expected_docker_version" ]] \
    || fail "Docker Server version mismatch: expected $expected_docker_version, got $docker_server_version"
  [[ $existing_runtime == true || "$compose_version" == "$expected_compose_version" ]] \
    || fail "Docker Compose runtime version mismatch: expected $expected_compose_version, got $compose_version"

  # Preserve explicit minimum-version diagnostics for unsupported older runtimes.
  docker_version=$docker_server_version
  docker_major=$(echo "$docker_version" | cut -d. -f1)
  if [[ "$docker_major" -lt 24 ]]; then
    fail "Docker $docker_version is too old; minimum required is 24.0"
  fi
  compose_major=$(echo "$compose_version" | cut -d. -f1)
  if [[ "$compose_major" -lt 2 ]]; then
    fail "Docker Compose $compose_version is too old; minimum required is v2"
  fi
}
verify_container_runtime

# Verify effective apt versions match pinned versions
docker_pkg_version=$(dpkg-query -W -f='${Version}' docker.io 2>/dev/null || echo "")
if [[ $existing_runtime == false && "$docker_pkg_version" != "$DOCKER_APT_VERSION" ]]; then
  fail "Docker apt version mismatch: expected $DOCKER_APT_VERSION, got $docker_pkg_version"
fi
compose_pkg_version=$(dpkg-query -W -f='${Version}' docker-compose-v2 2>/dev/null || echo "")
if [[ $existing_runtime == false && "$compose_pkg_version" != "$COMPOSE_APT_VERSION" ]]; then
  fail "Docker Compose apt version mismatch: expected $COMPOSE_APT_VERSION, got $compose_pkg_version"
fi
if [[ $gpu_vendor == nvidia && $driver == unavailable ]]; then
  # A native driver cannot drive a GPU-P device; it must come from the Hyper-V host.
  [[ ! -c /dev/dxg ]] || fail "Hyper-V GPU-P device /dev/dxg found, but nvidia-smi from /usr/lib/wsl/lib does not work; copy the host NVIDIA driver files instead of installing a native driver; no changes made"
  apt-get install -y -qq ubuntu-drivers-common
  ubuntu-drivers install || fail "NVIDIA driver installation failed"
fi
if [[ $gpu_vendor == nvidia ]] && ! { nvidia-smi >/dev/null 2>&1 && docker info --format '{{json .Runtimes}}' | grep -q nvidia; }; then
  progress "Installing NVIDIA Container Toolkit"
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | gpg --batch --yes --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#' \
    > /etc/apt/sources.list.d/nvidia-container-toolkit.list
  # umask 077 above: apt verifies signatures as the unprivileged _apt user, which must read the key.
  chmod 0644 /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg /etc/apt/sources.list.d/nvidia-container-toolkit.list
  apt-get update -qq
  apt-get install -y -qq nvidia-container-toolkit
  nvidia-ctk runtime configure --runtime=docker
  systemctl restart docker
  docker info --format '{{json .Runtimes}}' | grep -q nvidia \
    || fail "NVIDIA container runtime was not registered with Docker"
  nvidia-smi >/dev/null 2>&1 \
    || fail "NVIDIA driver was installed but is not active; reboot the host and rerun bootstrap"
  IFS=, read -r gpu_name gpu_vram_mb driver < <(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits | head -1)
  cuda=$(nvidia-smi | sed -En 's/.*CUDA (UMD )?Version: ([^ ]*).*/\2/p' | head -1); cuda=${cuda:-unavailable}
elif [[ $gpu_vendor == amd && $existing_runtime == false ]]; then
  [[ $arch == amd64 ]] || fail "AMD ROCm runtime currently requires amd64"
  # Skip ROCm installation if no actual AMD GPU hardware is present (e.g., CI runners)
  if [[ ! -c /dev/kfd || ! -d /dev/dri ]]; then
    progress "No AMD GPU hardware detected (/dev/kfd or /dev/dri missing); skipping ROCm installation"
    gpu_vendor=none
    gpu_name="GPU not found"
    driver=unavailable
    cuda=unavailable
  else
    progress "Installing AMD ROCm container runtime"
    rocm_version=${VERTEP_ROCM_VERSION:-6.4.1}
    curl -fsSL https://repo.radeon.com/rocm/rocm.gpg.key \
      | gpg --batch --yes --dearmor -o /usr/share/keyrings/rocm.gpg
    chmod 0644 /usr/share/keyrings/rocm.gpg  # readable by apt's _apt user despite umask 077
    printf 'deb [arch=amd64 signed-by=/usr/share/keyrings/rocm.gpg] https://repo.radeon.com/rocm/apt/%s noble main\n' "$rocm_version" \
      > /etc/apt/sources.list.d/rocm.list
    apt-get update -qq
    apt-get install -y -qq rocm-hip-runtime rocminfo
    [[ -c /dev/kfd && -d /dev/dri ]] || fail "AMD GPU devices /dev/kfd and /dev/dri are unavailable"
    rocminfo >/dev/null || fail "ROCm runtime cannot access the AMD GPU"
    driver=$(cat /sys/module/amdgpu/version 2>/dev/null || echo kernel)
    cuda="rocm-$rocm_version"
  fi
fi

nvidia_device_driver=nvidia
nvidia_device_id=all
if [[ $gpu_vendor == nvidia && -c /dev/dxg ]] &&
   docker info --format '{{json .DiscoveredDevices}}' 2>/dev/null |
     jq -e 'any(.[]?; .Source == "cdi" and .ID == "nvidia.com/gpu=all")' >/dev/null; then
  nvidia_device_driver=cdi
  nvidia_device_id=nvidia.com/gpu=all
fi

progress "Preparing immutable Vertep runtime"
install -d -m 0750 "$INSTALL_ROOT"/{data,config,logs,backups,storage,models,runtime,tls}
# #573: shared Vertep tree on the system disk (owner 04.12.2026); never holds secrets.
# D11: Explicitly create share root with 0755 for SMB access
install -d -m 0755 /vertep_share
install -d -m 0755 /vertep_share/{library,inbox} /vertep_share/work/jobs \
  /vertep_share/assets/{characters,brands,workflows} \
  /vertep_share/models/{ollama,tts,stt,musetalk} \
  /vertep_share/models/comfyui/{checkpoints,loras,vae,clip,clip_vision,unet,diffusion_models,text_encoders,controlnet,upscale_models,embeddings}
install -d -m 0700 /vertep_share/.vertep/tmp
# D11: Install and configure Samba for /vertep_share
if ! dpkg -l samba 2>/dev/null | grep -q '^ii'; then
  apt-get update -qq && apt-get install -y -qq samba
fi
cat > /etc/samba/smb.conf <<'SMB_EOF'
[global]
   workgroup = WORKGROUP
   server string = Vertep Share
   security = user
   map to guest = Bad User
   passdb backend = tdbsam
   printing = bsd
   printcap name = /dev/null
   load printers = no
   disable spoolss = yes
   min protocol = SMB2
   server min protocol = SMB2
   log file = /var/log/samba/log.%m
   max log size = 1000
   panic action = /usr/share/samba/panic-action %d

[vertep_share]
   path = /vertep_share
   browseable = yes
   read only = no
   force create mode = 0644
   force directory mode = 0755
   guest ok = yes
   guest only = yes
   public = yes
SMB_EOF
systemctl enable --now smbd nmbd 2>/dev/null || true

# An installed system must never be moved to an older release by re-running bootstrap
# (for example after a release was withdrawn and `latest` fell back): the database may
# already be on a newer schema. The update agent has the same guard; bootstrap did not.
refuse_downgrade(){
  local candidate=$1 installed
  installed=$(awk -F= '$1=="VERTEP_VERSION"{v=substr($0,index($0,"=")+1)} END{print v}' \
    "$INSTALL_ROOT/.env" 2>/dev/null || true)
  [[ -n $installed && $installed != "$candidate" ]] || return 0
  if [[ $(printf '%s\n%s\n' "$installed" "$candidate" | sort -V | tail -1) == "$installed" ]]; then
    [[ ${VERTEP_ALLOW_DOWNGRADE:-} == 1 ]] \
      || fail "installed Vertep $installed is newer than release $candidate; refusing to downgrade (set VERTEP_ALLOW_DOWNGRADE=1 to override)"
  fi
}

# A system that the update agent already moved to the immutable release layout runs from
# `$INSTALL_ROOT/current`, not from the flat files bootstrap copies. Re-running bootstrap must
# therefore snapshot it (so `vertep rollback` works) and activate the new release the same
# way `vertep apply-update` does, or `.env` and `current` would describe different releases.
snapshot_installed_system(){
  [[ -L "$INSTALL_ROOT/current" && -f "$INSTALL_ROOT/.env" ]] || return 0
  local target=$1 backup running=()
  backup="$INSTALL_ROOT/backups/bootstrap-$(date +%Y%m%d-%H%M%S)"
  progress "Backing up the installed system before changing it"
  install -d -m 0700 "$backup"
  printf '%s\n' "$target" > "$backup/target-version"
  # The system is live while this runs: CORE keeps appending to config/update/*. GNU tar exits 1
  # for a file that changed or vanished while being read (the archive is still valid), and only
  # 2 is fatal. Without this, set -e ends bootstrap silently right after the progress line.
  local tar_status=0
  tar --warning=no-file-changed --warning=no-file-removed \
    --exclude=.git --exclude=./backups --exclude=./runtime --exclude=./releases \
    --exclude=./current --exclude=./models --exclude=./storage --exclude=./data \
    --exclude=./logs --exclude='*.pyc' -czf "$backup/application.tar.gz" -C "$INSTALL_ROOT" . \
    || tar_status=$?
  (( tar_status <= 1 )) || fail "application backup failed; the installed system was not modified"
  cp -a "$INSTALL_ROOT/.env" "$INSTALL_ROOT/config" "$backup/"
  local old_compose=(docker compose --env-file "$INSTALL_ROOT/.env" -f "$INSTALL_ROOT/current/docker-compose.yml")
  mapfile -t running < <("${old_compose[@]}" ps --status running --services 2>/dev/null || true)
  if [[ " ${running[*]:-} " == *" postgres "* ]]; then
    "${old_compose[@]}" exec -T postgres pg_dump -U vertep vertep > "$backup/postgres.sql" \
      || fail "database backup failed; the installed system was not modified"
    [[ -s "$backup/postgres.sql" ]] \
      || fail "database backup is empty; the installed system was not modified"
    touch "$backup/database-restore-required"
  fi
  (cd "$backup" && find . -type f ! -name SHA256SUMS -print0 \
    | sort -z | xargs -0 sha256sum > SHA256SUMS)
  printf '%s\n' "$backup" > "$INSTALL_ROOT/.vertep-last-good"
  snapshot_taken=true
}
activate_installed_release(){
  local payload=$1 target=$2 active
  [[ -L "$INSTALL_ROOT/current" ]] || return 0
  active=$(basename "$(readlink "$INSTALL_ROOT/current")")
  [[ $active != "$target" ]] || return 0
  if [[ ! -d "$INSTALL_ROOT/releases/$target" ]]; then
    python3 "$INSTALL_ROOT/scripts/release-layout.py" prepare "$INSTALL_ROOT" "$payload::$target" >/dev/null
  fi
  python3 "$INSTALL_ROOT/scripts/release-layout.py" activate "$INSTALL_ROOT" "$target"
  bootstrap_mutated=true
}

if [[ "$DOWNLOAD_ORIGIN" == *"api.github.com"* ]]; then
  progress "Resolving signed GitHub runtime release"
  release_json=$release_probe
  tag=$(printf '%s' "$release_json" | jq -er '.tag_name')
  version=${tag#v}
  refuse_downgrade "$version"
  asset_name="vertep-runtime-${version}.tar.gz"
  bundle_url=$(printf '%s' "$release_json" | jq -er --arg name "$asset_name" \
    '.assets[] | select(.name == $name) | .browser_download_url') \
    || fail "GitHub release $tag has no $asset_name asset"
  bundle_tmp=$(mktemp); bundle_root=$(mktemp -d)
  trap 'rm -f "$bundle_tmp"; rm -rf "$bundle_root"' EXIT
  curl -fsSL "$bundle_url" -o "$bundle_tmp" || fail "Failed to download $asset_name"
  python3 - "$bundle_tmp" "$bundle_root" <<'PY'
import pathlib, sys, tarfile
archive, destination = sys.argv[1:]
root = pathlib.Path(destination).resolve()
with tarfile.open(archive, "r:gz") as source:
    for member in source.getmembers():
        name = pathlib.PurePosixPath(member.name)
        target = (root / pathlib.Path(*name.parts)).resolve()
        if (name.is_absolute() or ".." in name.parts or member.issym() or member.islnk()
                or member.isdev() or (target != root and root not in target.parents)):
            raise SystemExit(f"unsafe runtime bundle member: {member.name}")
    source.extractall(root)
PY
  manifest_tmp="$bundle_root/manifest.json"
  [[ -f $manifest_tmp ]] || fail "Runtime bundle has no manifest.json"
  public_key_tmp=$(mktemp); canonical_tmp=$(mktemp); signature_tmp=$(mktemp)
  cat > "$public_key_tmp" <<'BOOTSTRAP_PUBLIC_KEY'
-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAuCVLrHiR6yVAY+tTf1oK
ggwyZO5kuH7HMUxElIPdLlfuLkj5Q9WA1CdyjZLvIvKVxUMIPxYu7om7fnmRk+LF
o7h926Wq00rSri0elYSqoZ7i8bXYrD7/fH9/TDRVQVKa8qJ7yDI7bYeg7MZGd1Bn
U0u2/bUT16qaPOSwaCYgthFyMDMUPMLokxypuk0cvhr6g0LLXD2TUGALA1D/btu5
TozgX3rjAw9Tan990XefC1LT3krScRBG7GMv4ALfq2N1AQbbyfnjkQf5a6TsF61E
4nMjZmO0RcNky8n/tG7KqmWz+w2WpwHlriuTJPJxEU4unZb1pSmFQB8VGEaxACRe
AKd7AJOENZ4XbwIjme/zfRhHAvVrxGBHp681he1kwO60+vHu3zIm2GCVvDI/JP7F
jKMVLW+e77/nGMhEXv6K5X8S8eK8JO1m02oT7GlpH13IMLbsPZbcqPpJKNM68XmQ
yuC2ZNHe3ikH7JOa+xbEBQe/Q3e0o1fxSBdI8JwnFL7BAgMBAAE=
-----END PUBLIC KEY-----
BOOTSTRAP_PUBLIC_KEY
  python3 - "$manifest_tmp" "$canonical_tmp" "$signature_tmp" "$bundle_root" <<'PY'
import base64, hashlib, json, pathlib, sys
source, canonical, signature, bundle = sys.argv[1:]
root = pathlib.Path(bundle).resolve()
manifest = json.load(open(source, encoding="utf-8"))
encoded = manifest.pop("signature", None)
if not isinstance(encoded, str):
    raise SystemExit("runtime manifest has no signature")
open(canonical, "wb").write(json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
open(signature, "wb").write(base64.b64decode(encoded, validate=True))
for name, metadata in manifest.get("files", {}).items():
    relative = pathlib.PurePosixPath(name)
    path = (root / pathlib.Path(*relative.parts)).resolve()
    if relative.is_absolute() or ".." in relative.parts or root not in path.parents or not path.is_file():
        raise SystemExit(f"unsafe or missing runtime artifact: {name}")
    if path.stat().st_size != metadata.get("size"):
        raise SystemExit(f"runtime artifact size mismatch: {name}")
    if hashlib.sha256(path.read_bytes()).hexdigest() != metadata.get("sha256"):
        raise SystemExit(f"runtime artifact checksum mismatch: {name}")
PY
  openssl dgst -sha256 -verify "$public_key_tmp" -signature "$signature_tmp" "$canonical_tmp" >/dev/null \
    || fail "runtime manifest signature verification failed"
  [[ $(jq -er '.version' "$manifest_tmp") == "$version" ]] \
    || fail "GitHub release tag and runtime manifest version differ"
  chmod -R u+rX,g+rX,o-rwx "$bundle_root"
  snapshot_installed_system "$version"
  cp -a "$bundle_root"/. "$INSTALL_ROOT/"
  activate_installed_release "$bundle_root" "$version"
else
  manifest_tmp=$(mktemp); trap 'rm -f "$manifest_tmp"' EXIT
  curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/stable/manifest.json" -o "$manifest_tmp"
  public_key_tmp=$(mktemp); canonical_tmp=$(mktemp); signature_tmp=$(mktemp)
  trap 'rm -f "$manifest_tmp" "$public_key_tmp" "$canonical_tmp" "$signature_tmp"' EXIT
  cat > "$public_key_tmp" <<'BOOTSTRAP_PUBLIC_KEY'
-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAuCVLrHiR6yVAY+tTf1oK
ggwyZO5kuH7HMUxElIPdLlfuLkj5Q9WA1CdyjZLvIvKVxUMIPxYu7om7fnmRk+LF
o7h926Wq00rSri0elYSqoZ7i8bXYrD7/fH9/TDRVQVKa8qJ7yDI7bYeg7MZGd1Bn
U0u2/bUT16qaPOSwaCYgthFyMDMUPMLokxypuk0cvhr6g0LLXD2TUGALA1D/btu5
TozgX3rjAw9Tan990XefC1LT3krScRBG7GMv4ALfq2N1AQbbyfnjkQf5a6TsF61E
4nMjZmO0RcNky8n/tG7KqmWz+w2WpwHlriuTJPJxEU4unZb1pSmFQB8VGEaxACRe
AKd7AJOENZ4XbwIjme/zfRhHAvVrxGBHp681he1kwO60+vHu3zIm2GCVvDI/JP7F
jKMVLW+e77/nGMhEXv6K5X8S8eK8JO1m02oT7GlpH13IMLbsPZbcqPpJKNM68XmQ
yuC2ZNHe3ikH7JOa+xbEBQe/Q3e0o1fxSBdI8JwnFL7BAgMBAAE=
-----END PUBLIC KEY-----
BOOTSTRAP_PUBLIC_KEY
  python3 - "$manifest_tmp" "$canonical_tmp" "$signature_tmp" <<'PY'
import base64, json, sys
source, canonical, signature = sys.argv[1:]
manifest = json.load(open(source, encoding="utf-8"))
encoded = manifest.pop("signature", None)
if not isinstance(encoded, str):
    raise SystemExit("runtime manifest has no signature")
open(canonical, "wb").write(json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
open(signature, "wb").write(base64.b64decode(encoded, validate=True))
PY
  openssl dgst -sha256 -verify "$public_key_tmp" -signature "$signature_tmp" "$canonical_tmp" >/dev/null \
    || fail "runtime manifest signature verification failed"
  jq -e '
    .schema == 2 and .product == "vertep" and
    (.release_sequence | type == "number" and . >= 1) and
    (.compatibility.core_api | type == "number" and . >= 1) and
    (.compatibility.worker_api | type == "number" and . >= 1) and
    (.compatibility.database_schema | type == "number" and . >= 1) and
    ((.deployment.execution | type == "object") or (.roles.profiles | type == "object" and length > 0)) and
    (.sbom.format == "CycloneDX-JSON")
  ' "$manifest_tmp" >/dev/null || fail "runtime manifest contract is invalid"
  version=$(jq -er '.version' "$manifest_tmp")
  refuse_downgrade "$version"
  if jq -e '.deployment.execution | type == "object"' "$manifest_tmp" >/dev/null; then
    mirror_root=$(mktemp -d)
    mirror_index=$(mktemp)
    trap 'rm -rf "$mirror_root"; rm -f "$mirror_index" "$manifest_tmp" "$public_key_tmp" "$canonical_tmp" "$signature_tmp"' EXIT
    python3 - "$manifest_tmp" > "$mirror_index" <<'PYTHON'
import json
import re
import sys
from pathlib import Path

contract = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
files = contract["files"]
if "config/deployment-services.json" not in files:
    raise SystemExit("signed deployment inventory is missing")
for name, entry in sorted(files.items()):
    sha = entry.get("sha256")
    size = entry.get("size")
    if (name == "manifest.json" or not re.fullmatch(r"[A-Za-z0-9._/-]+", name)
            or any(part in {"", ".", ".."} for part in name.split("/"))
            or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
            or type(size) is not int or size < 0):
        raise SystemExit("invalid signed mirror artifact")
    print(f"{sha}\t{size}\t{name}")
PYTHON
    while IFS=$'\t' read -r sha size relative; do
      destination="$mirror_root/$relative"
      install -d -m 0750 "$(dirname "$destination")"
      curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/$relative" -o "$destination"
      [[ $(wc -c < "$destination") == "$size" ]] || fail "runtime artifact size mismatch: $relative"
      printf '%s  %s\n' "$sha" "$destination" | sha256sum -c - >/dev/null
    done < "$mirror_index"
    for executable in "$mirror_root/scripts/vertep" "$mirror_root/scripts/"*.py; do
      [[ ! -f $executable ]] || chmod 0750 "$executable"
    done
    install -m 0640 "$manifest_tmp" "$mirror_root/manifest.json"
    snapshot_installed_system "$version"
    cp -a "$mirror_root"/. "$INSTALL_ROOT/"
    activate_installed_release "$mirror_root" "$version"
  else
    compose_sha=$(jq -er '.files["docker-compose.yml"].sha256' "$manifest_tmp")
    compose_amd_sha=$(jq -er '.files["docker-compose.amd.yml"].sha256' "$manifest_tmp")
    compose_nvidia_sha=$(jq -er '.files["docker-compose.nvidia.yml"].sha256' "$manifest_tmp")
    proxy_sha=$(jq -er '.files["proxy.conf"].sha256' "$manifest_tmp")
    planner_sha=$(jq -er '.files["deployment-plan.py"].sha256' "$manifest_tmp")
    update_agent_sha=$(jq -er '.files["update-agent.py"].sha256' "$manifest_tmp")
    vertep_cli_sha=$(jq -er '.files["vertep"].sha256' "$manifest_tmp")
    safe_extract_sha=$(jq -er '.files["safe-extract.py"].sha256' "$manifest_tmp")
    release_layout_sha=$(jq -er '.files["release-layout.py"].sha256' "$manifest_tmp")
    deployment_apply_sha=$(jq -er '.files["apply-deployment.py"].sha256' "$manifest_tmp")
    sbom_file=$(jq -er '.sbom.file' "$manifest_tmp")
    sbom_sha=$(jq -er '.sbom.sha256' "$manifest_tmp")
    [[ $sbom_file != /* && $sbom_file != *..* ]] || fail "runtime manifest contains an unsafe SBOM path"
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/docker-compose.yml" -o "$INSTALL_ROOT/docker-compose.yml"
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/docker-compose.amd.yml" -o "$INSTALL_ROOT/docker-compose.amd.yml"
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/docker-compose.nvidia.yml" -o "$INSTALL_ROOT/docker-compose.nvidia.yml"
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/proxy.conf" -o "$INSTALL_ROOT/runtime/proxy.conf"
    if jq -e 'has("roles")' "$manifest_tmp" >/dev/null; then
      roles_file=$(jq -er '.roles.catalog_file | select(. == "node_roles.json" or . == "config/node_roles.json")' "$manifest_tmp")
      roles_sha=$(jq -er --arg name "$roles_file" '.files[$name].sha256' "$manifest_tmp")
      curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/$roles_file" -o "$INSTALL_ROOT/config/node_roles.json"
      printf '%s  %s\n' "$roles_sha" "$INSTALL_ROOT/config/node_roles.json" | sha256sum -c - >/dev/null
    fi
    if jq -e '.files["config/deployment-services.json"]' "$manifest_tmp" >/dev/null; then
      deployment_sha=$(jq -er '.files["config/deployment-services.json"].sha256' "$manifest_tmp")
      curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/config/deployment-services.json" -o "$INSTALL_ROOT/config/deployment-services.json"
      printf '%s  %s\n' "$deployment_sha" "$INSTALL_ROOT/config/deployment-services.json" | sha256sum -c - >/dev/null
    fi
    install -d -m 0750 "$INSTALL_ROOT/scripts"
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/update-agent.py" -o "$INSTALL_ROOT/scripts/update-agent.py"
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/vertep" -o "$INSTALL_ROOT/scripts/vertep"
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/safe-extract.py" -o "$INSTALL_ROOT/scripts/safe-extract.py"
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/release-layout.py" -o "$INSTALL_ROOT/scripts/release-layout.py"
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/apply-deployment.py" -o "$INSTALL_ROOT/scripts/apply-deployment.py"
    if jq -e '.files["scripts/vertep-cli.py"] // .files["vertep-cli.py"]' "$manifest_tmp" >/dev/null; then
      vertep_py_path=$(jq -er 'if .files["scripts/vertep-cli.py"] then "scripts/vertep-cli.py" else "vertep-cli.py" end' "$manifest_tmp")
      vertep_py_sha=$(jq -er '.files["scripts/vertep-cli.py"].sha256 // .files["vertep-cli.py"].sha256' "$manifest_tmp")
      curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/$vertep_py_path" -o "$INSTALL_ROOT/scripts/vertep-cli.py"
      printf '%s  %s\n' "$vertep_py_sha" "$INSTALL_ROOT/scripts/vertep-cli.py" | sha256sum -c - >/dev/null
    fi
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/$sbom_file" -o "$INSTALL_ROOT/config/release-sbom.cdx.json"
    printf '%s  %s\n' "$compose_sha" "$INSTALL_ROOT/docker-compose.yml" | sha256sum -c - >/dev/null
    printf '%s  %s\n' "$compose_amd_sha" "$INSTALL_ROOT/docker-compose.amd.yml" | sha256sum -c - >/dev/null
    printf '%s  %s\n' "$compose_nvidia_sha" "$INSTALL_ROOT/docker-compose.nvidia.yml" | sha256sum -c - >/dev/null
    printf '%s  %s\n' "$proxy_sha" "$INSTALL_ROOT/runtime/proxy.conf" | sha256sum -c - >/dev/null
    printf '%s  %s\n' "$update_agent_sha" "$INSTALL_ROOT/scripts/update-agent.py" | sha256sum -c - >/dev/null
    printf '%s  %s\n' "$vertep_cli_sha" "$INSTALL_ROOT/scripts/vertep" | sha256sum -c - >/dev/null
    printf '%s  %s\n' "$safe_extract_sha" "$INSTALL_ROOT/scripts/safe-extract.py" | sha256sum -c - >/dev/null
    printf '%s  %s\n' "$release_layout_sha" "$INSTALL_ROOT/scripts/release-layout.py" | sha256sum -c - >/dev/null
    printf '%s  %s\n' "$deployment_apply_sha" "$INSTALL_ROOT/scripts/apply-deployment.py" | sha256sum -c - >/dev/null
    printf '%s  %s\n' "$sbom_sha" "$INSTALL_ROOT/config/release-sbom.cdx.json" | sha256sum -c - >/dev/null
  fi
fi
chmod 0750 "$INSTALL_ROOT/scripts/vertep" "$INSTALL_ROOT/scripts/"*.py
ln -sfn "$INSTALL_ROOT/scripts/vertep" /usr/local/bin/vertep
planner_sha=$(jq -er '.files["runtime/deployment-plan.py"].sha256 // .files["deployment-plan.py"].sha256' "$manifest_tmp")
monitoring_files=(
  monitoring/prometheus.yml monitoring/alerts.yml monitoring/loki.yml monitoring/promtail.yml
  monitoring/grafana/provisioning/datasources/vertep.yml
  monitoring/grafana/provisioning/dashboards/vertep.yml
  monitoring/grafana/dashboards/fleet.json
)
for relative in "${monitoring_files[@]}"; do
  artifact_sha=$(jq -er --arg name "$relative" '.files[$name].sha256' "$manifest_tmp")
  destination="$INSTALL_ROOT/$relative"
  install -d -m 0750 "$(dirname "$destination")"
  [[ -f $destination ]] || curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/$relative" -o "$destination"
  printf '%s  %s\n' "$artifact_sha" "$destination" | sha256sum -c - >/dev/null
  chmod 0640 "$destination"
done
if [[ -f "$INSTALL_ROOT/scripts/remove-vertep.py" ]]; then
  python3 "$INSTALL_ROOT/scripts/remove-vertep.py" --root "$INSTALL_ROOT" --record
fi
# --- UI address (#507) begin ---
# The address printed after install/update. A configured address wins:
# PUBLIC_URL, then an explicitly set WEB_DOMAIN (VERTEP_WEB_DOMAIN or a .env
# value that is not just this host's default name). Without one, every global
# address of the host is a candidate; several are all shown instead of
# arbitrarily promoting the first one (multi-NIC hosts).
ui_url_for_host(){
  local host=$1
  if [[ $host == *:* && $host != \[* ]]; then
    host="[$host]"
  fi
  printf 'https://%s:8443/' "$host"
}
# A host is a valid IPv4/IPv6 address (each octet 0-255, a well-formed IPv6) or
# a DNS name (labels of 1-63 letters/digits/hyphens); anything else is refused.
ui_valid_host(){
  python3 - "$1" <<'PY'
import ipaddress, re, sys
host = sys.argv[1]
try:
    ipaddress.ip_address(host)
    sys.exit(0)
except ValueError:
    pass
label = re.compile(r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)")
looks_numeric = re.fullmatch(r"[0-9.]+", host) is not None
ok = 0 < len(host) <= 253 and not looks_numeric and all(label.fullmatch(part) for part in host.split("."))
sys.exit(0 if ok else 1)
PY
}
ui_address_candidates(){
  local -a found=()
  local line name address
  if command -v ip >/dev/null 2>&1; then
    while read -r line; do
      name=$(awk '{print $2}' <<<"$line")
      address=$(awk '{print $4}' <<<"$line")
      address=${address%%/*}
      case $name in docker*|br-*|veth*|virbr*|cni*|flannel*|lo) continue ;; esac
      ui_valid_host "$address" && found+=("$address")
    done < <(ip -o addr show scope global 2>/dev/null)
  fi
  if ((${#found[@]} == 0)); then
    for address in $(hostname -I 2>/dev/null); do
      case $address in 127.*|::1|fe80:*|172.17.*) continue ;; esac
      ui_valid_host "$address" && found+=("$address")
    done
  fi
  ((${#found[@]})) && printf '%s\n' "${found[@]}" | awk '!seen[$0]++'
  return 0
}
# PUBLIC_URL -> "<scheme>://<host>[:port][/path]/", or failure for anything that
# is not a plain http(s) base URL (credentials, query, fragment, invalid host or port).
ui_normalize_public_url(){
  python3 - "$1" <<'PY'
import ipaddress, re, sys
from urllib.parse import urlsplit
value = sys.argv[1].strip()
try:
    parts = urlsplit(value)
    port = parts.port
except ValueError:
    sys.exit(1)
host = parts.hostname or ""
if parts.scheme not in {"http", "https"} or not host or parts.username or parts.password \
        or parts.query or parts.fragment or "?" in value or "#" in value or (port is not None and not 0 < port < 65536):
    sys.exit(1)
try:
    address = ipaddress.ip_address(host)
    shown = f"[{address.compressed}]" if address.version == 6 else address.compressed
except ValueError:
    label = re.compile(r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)")
    if re.fullmatch(r"[0-9.]+", host) or len(host) > 253 or not all(label.fullmatch(p) for p in host.split(".")):
        sys.exit(1)
    shown = host
path = parts.path.rstrip("/")
if path and not re.fullmatch(r"(/[A-Za-z0-9._~-]+)+", path):
    sys.exit(1)
print(f"{parts.scheme}://{shown}{':' + str(port) if port else ''}{path}/", end="")
PY
}
ui_configured_base(){
  local public_url web_domain default_name
  public_url=$(env_value PUBLIC_URL)
  if [[ -n $public_url ]] && public_url=$(ui_normalize_public_url "$public_url"); then
    printf '%s' "$public_url"
    return 0
  fi
  web_domain=${VERTEP_WEB_DOMAIN:-$(env_value WEB_DOMAIN)}
  default_name=$(hostname -f 2>/dev/null || hostname)
  if [[ -n $web_domain && ( -n ${VERTEP_WEB_DOMAIN:-} || $web_domain != "$default_name" ) ]] \
      && ui_valid_host "$web_domain"; then
    ui_url_for_host "$web_domain"
    return 0
  fi
  return 1
}
# Prints the UI base URLs, one per line; the first is opened when it is the only one.
ui_base_urls(){
  local configured candidate
  if configured=$(ui_configured_base); then
    printf '%s\n' "$configured"
    return 0
  fi
  while read -r candidate; do
    [[ -n $candidate ]] && printf '%s\n' "$(ui_url_for_host "$candidate")"
  done < <(ui_address_candidates)
  return 0
}
# --- UI address (#507) end ---
env_value(){
  local key=$1
  [[ -f "$INSTALL_ROOT/.env" ]] || return 0
  awk -v key="$key" 'index($0, key "=") == 1 {value=substr($0, length(key)+2)} END {print value}' \
    "$INSTALL_ROOT/.env"
}
existing_node_role=$(env_value NODE_ROLE)
existing_additional_roles=$(env_value NODE_ADDITIONAL_ROLES)
# Owner decision 16.11.2026: on an existing installation the applied deployment plan
# (written by the First Run Wizard and Settings -> Roles) is the source of the roles;
# .env follows the applied deployment plan.
applied_plan="$INSTALL_ROOT/config/deployment-plan.json"
plan_role=""; plan_additional_roles=""
if [[ -f $applied_plan ]]; then
  plan_role=$(jq -r '
    if .schema != 2 then .role // empty
    elif .setup_pending then empty
    elif (.system_components | index("core")) then "core"
    else (.selected_modules[0] // "worker") | if . == "image" then "gpu" elif . == "audio" then "voice" else . end
    end
  ' "$applied_plan" 2>/dev/null || true)
  plan_additional_roles=$(jq -r '
    if .schema != 2 then .additional_roles // []
    elif (.setup_pending | not) and (.system_components | index("core")) then
      [.selected_modules[] | if . == "image" then "gpu" elif . == "audio" then "voice" else . end] | sort
    else [] end | join(",")
  ' "$applied_plan" 2>/dev/null || true)
  [[ $plan_role == unassigned ]] && plan_role=""
fi
NODE_ROLE=${plan_role:-${existing_node_role:-unassigned}}
if [[ -n $plan_role ]]; then
  ADDITIONAL_ROLES=$plan_additional_roles
else
  ADDITIONAL_ROLES=${existing_additional_roles:-}
fi
if [[ -n $plan_role && ( $plan_role != "${existing_node_role:-}" || $plan_additional_roles != "${existing_additional_roles:-}" ) ]]; then
  printf 'VERTEP: roles follow the applied deployment plan (%s%s); .env had %s%s\n' \
    "$plan_role" "${plan_additional_roles:+ +$plan_additional_roles}" \
    "${existing_node_role:-none}" "${existing_additional_roles:+ +$existing_additional_roles}" >&2
fi
# The role and additional roles are chosen in the First Run Wizard; bootstrap starts
# only the base services on a fresh installation.
if [[ "$NODE_ROLE" != "core" ]]; then
  ADDITIONAL_ROLES=""
fi
# Owner decision 16.11.2026: an install or update goes through on a host without a GPU;
# an active additional gpu role (it runs ComfyUI) is switched off there and stays off
# until it is enabled again on a host with a GPU. A dedicated gpu node still fails below.
signed_deployment=false
if jq -e 'has("deployment")' "$manifest_tmp" >/dev/null; then
  jq -e '
    def services($images):
      type == "array" and length > 0 and
      all(.[]; type == "string" and (. as $service | $images | has($service)));
    .images as $images |
    .deployment | type == "object" and
    (.core | services($images)) and (.worker | services($images)) and
    (.modules | type == "object" and length > 0 and all(.[]; services($images)))
  ' "$manifest_tmp" >/dev/null || fail "signed deployment service inventory is invalid"
  mapfile -t BOOTSTRAP_SERVICES < <(jq -r '.deployment.core[]' "$manifest_tmp")
  signed_deployment=true
fi

deployment_module(){
  case "$1" in
    gpu) printf '%s' image ;;
    voice) printf '%s' audio ;;
    *) printf '%s' "$1" ;;
  esac
}
signed_execution=false
if jq -e '.deployment.execution | type == "object"' "$manifest_tmp" >/dev/null; then
  jq -e --slurpfile inventory "$INSTALL_ROOT/config/deployment-services.json" '
    .deployment == $inventory[0] and
    (.files["config/deployment-services.json"].sha256 | test("^[0-9a-f]{64}$")) and
    ((.deployment.execution | keys) == ([ "core", (.deployment.modules | keys[]) ] | sort))
  ' "$manifest_tmp" >/dev/null || fail "signed execution definitions are inconsistent"
  signed_execution=true
fi

gpu_role_disabled=false
if [[ $gpu_vendor == none && ",${ADDITIONAL_ROLES// /}," == *",gpu,"* ]]; then
  ADDITIONAL_ROLES=$(printf '%s\n' ${ADDITIONAL_ROLES//,/ } | grep -vx gpu | paste -sd, - || true)
  gpu_role_disabled=true
  printf 'VERTEP: no NVIDIA or AMD GPU detected; the additional role gpu (ComfyUI) is switched off\n' >&2
fi
if [[ $NODE_ROLE == worker && $signed_deployment == true ]]; then
  mapfile -t role_services < <(jq -r '.deployment.worker[]' "$manifest_tmp")
elif [[ $NODE_ROLE == core && $signed_deployment == true ]]; then
  mapfile -t role_services < <(jq -r '.deployment.core[], .deployment.worker[]' "$manifest_tmp")
elif [[ $NODE_ROLE != unassigned && $signed_execution == true ]]; then
  module=$(deployment_module "$NODE_ROLE")
  module_services=$(jq -er --arg module "$module" '.deployment.worker[], .deployment.modules[$module][]' "$manifest_tmp") \
    || fail "module $module is absent from the signed deployment inventory"
  mapfile -t role_services <<< "$module_services"
elif [[ "$NODE_ROLE" != "unassigned" ]]; then
  jq -e --arg role "$NODE_ROLE" 'has($role)' "$INSTALL_ROOT/config/node_roles.json" >/dev/null \
    || fail "node role $NODE_ROLE is absent from the signed role catalog"
  mapfile -t role_services < <(jq -r --arg role "$NODE_ROLE" '.[$role].services[]' \
    "$INSTALL_ROOT/config/node_roles.json")
fi
additional_services=()
if [[ -n "$ADDITIONAL_ROLES" ]]; then
  IFS=',' read -ra extra_role_list <<< "$ADDITIONAL_ROLES"
  for extra_role in "${extra_role_list[@]}"; do
    extra_role=$(echo "$extra_role" | tr -d ' ')
    [[ -z "$extra_role" ]] && continue
    if $signed_deployment; then
      module=$(deployment_module "$extra_role")
      module_services=$(jq -er --arg module "$module" '
        .deployment.worker[], .deployment.modules[$module][]
      ' "$manifest_tmp") || fail "module $module is absent from the signed deployment inventory"
    else
      module_services=$(jq -er --arg role "$extra_role" '.[$role].services[]' "$INSTALL_ROOT/config/node_roles.json")
    fi
    while IFS= read -r svc; do
      additional_services+=("$svc")
    done <<< "$module_services"
  done
fi
if [[ $NODE_ROLE != worker ]]; then
  role_services=("${BOOTSTRAP_SERVICES[@]}" "${role_services[@]}" "${additional_services[@]}")
fi
mapfile -t role_services < <(printf '%s\n' "${role_services[@]}" | awk '!seen[$0]++')
node_capabilities=""
if $signed_execution; then
  selected=()
  [[ $NODE_ROLE == core || $NODE_ROLE == worker || $NODE_ROLE == unassigned ]] \
    || selected+=("$(deployment_module "$NODE_ROLE")")
  IFS=',' read -ra extra_role_list <<< "$ADDITIONAL_ROLES"
  for extra_role in "${extra_role_list[@]}"; do
    [[ -z $extra_role ]] || selected+=("$(deployment_module "$extra_role")")
  done
  if (( ${#selected[@]} )); then
    node_capabilities=$(printf '%s\n' "${selected[@]}" | jq -Rsr --slurpfile manifest "$manifest_tmp" '
      split("\n") | map(select(length > 0)) |
      map(. as $module | $manifest[0].deployment.execution[$module].capabilities[]) |
      unique | join(",")
    ')
  fi
else
  node_capabilities=$(jq -r --arg role "$NODE_ROLE" '.[$role].capabilities[]?' \
    "$INSTALL_ROOT/config/node_roles.json" 2>/dev/null | paste -sd, - || true)
  if [[ -n "$ADDITIONAL_ROLES" ]]; then
    IFS=',' read -ra extra_role_list <<< "$ADDITIONAL_ROLES"
    for extra_role in "${extra_role_list[@]}"; do
      extra_role=$(echo "$extra_role" | tr -d ' ')
      [[ -z "$extra_role" ]] && continue
      extra_caps=$(jq -r --arg role "$extra_role" '.[$role].capabilities[]?' \
        "$INSTALL_ROOT/config/node_roles.json" 2>/dev/null | paste -sd, - || true)
      if [[ -n "$extra_caps" ]]; then
        node_capabilities="${node_capabilities:+$node_capabilities,}$extra_caps"
      fi
    done
  fi
fi
platform="linux/$arch"
if ! $signed_execution; then
jq -e --slurpfile catalog "$INSTALL_ROOT/config/node_roles.json" '
  . as $manifest |
  $manifest.roles.catalog_sha256 == $manifest.files[$manifest.roles.catalog_file].sha256 and
  ($manifest.roles.profiles | keys | sort) == ($catalog[0] | with_entries(select(.key != "version" and .key != "catalog_sha256")) | keys | sort) and
  all($catalog[0] | with_entries(select(.key != "version" and .key != "catalog_sha256")) | keys[]; . as $role |
    $manifest.roles.profiles[$role].services == $catalog[0][$role].services and
    $manifest.roles.profiles[$role].capabilities == $catalog[0][$role].capabilities and
    $manifest.roles.profiles[$role].modules == $catalog[0][$role].modules and
    all($manifest.roles.profiles[$role].services[]; . as $service |
        ($manifest.images[$service].digest | test("^sha256:[0-9a-f]{64}$"))))
' "$manifest_tmp" >/dev/null || fail "role catalog is inconsistent with the signed runtime contract"
fi
# #504: the separate panel container exists from 0.0.4.11 on. A release without
# a signed web-ui image still serves its panel from CORE, so the service is
# simply not part of that installation (never a failure, never an unsigned image).
if ! jq -e '.images["web-ui"].digest // empty' "$manifest_tmp" >/dev/null; then
  mapfile -t role_services < <(printf '%s\n' "${role_services[@]}" | grep -vx web-ui || true)
fi
for service in "${role_services[@]}"; do
  jq -e --arg service "$service" --arg platform "$platform" \
    '.images[$service].platforms | index($platform) != null' "$manifest_tmp" >/dev/null \
    || fail "service $service has no signed image for $platform"
done
comfyui_image_service=comfyui
[[ $gpu_vendor == amd ]] && comfyui_image_service=comfyui-amd
if printf '%s\n' "${role_services[@]}" | grep -qx comfyui && [[ $gpu_vendor == none ]]; then
  # ComfyUI needs a GPU runtime; without one it only crash-loops until the health
  # timeout. Fail now with the cause; there is no automatic CPU fallback.
  fail "role $NODE_ROLE${ADDITIONAL_ROLES:+ (+$ADDITIONAL_ROLES)} runs ComfyUI and needs an NVIDIA or AMD GPU, but none was detected"
fi
if printf '%s\n' "${role_services[@]}" | grep -qx comfyui; then
  jq -e --arg service "$comfyui_image_service" --arg platform "$platform" \
    '.images[$service].platforms | index($platform) != null' "$manifest_tmp" >/dev/null \
    || fail "ComfyUI image $comfyui_image_service has no signed image for $platform"
fi

secret(){ openssl rand -hex "$1"; }
existing_secret(){
  local file=$1 key=$2
  if [[ -s $file ]]; then
    tr -d '\r\n' < "$file"
  else
    env_value "$key"
  fi
}
postgres_password=$(existing_secret "$INSTALL_ROOT/config/postgres.password" POSTGRES_PASSWORD)
redis_password=$(existing_secret "$INSTALL_ROOT/config/redis.password" REDIS_PASSWORD)
encryption_key=$(existing_secret "$INSTALL_ROOT/config/backup.key" ENCRYPTION_KEY)
secret_store_passphrase=$(existing_secret "$INSTALL_ROOT/config/secret-store.passphrase" SECRET_STORE_PASSPHRASE)
moneyprinter_api_key=$(existing_secret "$INSTALL_ROOT/config/moneyprinter-api.key" MONEYPRINTER_API_KEY)
jwt_secret=$(env_value JWT_SECRET); worker_secret=$(env_value WORKER_SECRET)
internal_api_key=$(env_value INTERNAL_API_KEY); session_secret=$(env_value SESSION_SECRET)
grafana_password=$(env_value GRAFANA_ADMIN_PASSWORD); node_api_token=$(env_value NODE_API_TOKEN)
if [[ ( -f "$INSTALL_ROOT/config/secrets.enc.json" || -f "$INSTALL_ROOT/config/secret-store.key" ) && -z $secret_store_passphrase ]]; then
  fail "encrypted secret store exists but its passphrase file is missing"
fi
if command -v docker >/dev/null 2>&1 \
    && docker volume inspect vertep_postgres-data >/dev/null 2>&1 \
    && [[ -z $postgres_password ]]; then
  fail "existing PostgreSQL data volume found but its password is unavailable"
fi
if command -v docker >/dev/null 2>&1 \
    && docker volume inspect vertep_redis-data >/dev/null 2>&1 \
    && [[ -z $redis_password ]]; then
  fail "existing Redis data volume found but its password is unavailable"
fi
[[ -n $postgres_password ]] || postgres_password=$(secret 36)
[[ -n $redis_password ]] || redis_password=$(secret 36)
[[ -n $encryption_key ]] || encryption_key=$(secret 32)
[[ -n $secret_store_passphrase ]] || secret_store_passphrase=$(secret 48)
[[ -n $jwt_secret ]] || jwt_secret=$(secret 48)
[[ -n $worker_secret ]] || worker_secret=$(secret 48)
[[ -n $internal_api_key ]] || internal_api_key=$(secret 48)
[[ -n $session_secret ]] || session_secret=$(secret 48)
[[ -n $grafana_password ]] || grafana_password=$(secret 36)
[[ -n $node_api_token ]] || node_api_token=$(secret 48)
# The isolated MoneyPrinterTurbo runtime is opt-in (Issue #122 P2), but its key is
# always generated so enabling the profile later needs no manual secret handling.
[[ -n $moneyprinter_api_key ]] || moneyprinter_api_key=$(secret 32)
existing_web_domain=$(env_value WEB_DOMAIN)
WEB_DOMAIN=${VERTEP_WEB_DOMAIN:-${existing_web_domain:-$(hostname -f 2>/dev/null || hostname)}}
installation_complete=false
if [[ -f "$INSTALL_ROOT/config/installation.json" ]] \
    && jq -e '.completed_at | type == "string" and length > 0' \
         "$INSTALL_ROOT/config/installation.json" >/dev/null 2>&1; then
  installation_complete=true
fi
if [[ $installation_complete == true ]]; then
  setup_token=""
  setup_token_hash=$(env_value SETUP_TOKEN_HASH)
  setup_token_expires_at=$(env_value SETUP_TOKEN_EXPIRES_AT)
else
  setup_token=$(openssl rand -hex 6 | tr '[:lower:]' '[:upper:]')
  setup_token_hash=$(printf '%s' "$setup_token" | sha256sum | awk '{print $1}')
  setup_token_expires_at=$(date -u -d "+${VERTEP_SETUP_TOKEN_TTL_MINUTES:-60} minutes" +%Y-%m-%dT%H:%M:%SZ)
fi
resolved_image(){ jq -er --arg service "$1" '.images[$service] | .reference + "@" + .digest' "$manifest_tmp"; }
# moneyprinter is an opt-in profile, so a missing signed image must not fail the
# whole bootstrap: the profile simply stays unavailable for this install.
optional_image(){ jq -er --arg service "$1" '.images[$service] | .reference + "@" + .digest' "$manifest_tmp" 2>/dev/null || true; }
existing_env_tmp=$(mktemp)
[[ -f "$INSTALL_ROOT/.env" ]] && cp "$INSTALL_ROOT/.env" "$existing_env_tmp"
env_tmp=$(mktemp "$INSTALL_ROOT/.env.XXXXXX")
cat > "$env_tmp" <<EOF
VERTEP_VERSION=$version
VERTEP_IMAGE_REPOSITORY=${VERTEP_IMAGE_REPOSITORY:-registry.vertep.ai/vertep}
VERTEP_PROXY_IMAGE=$(resolved_image proxy)
VERTEP_WEB_UI_IMAGE=$(optional_image web-ui)
VERTEP_CORE_IMAGE=$(resolved_image core)
VERTEP_LICENSE_MANAGER_IMAGE=$(resolved_image license-manager)
VERTEP_DISPATCHER_IMAGE=$(resolved_image dispatcher)
VERTEP_SCHEDULER_IMAGE=$(resolved_image scheduler)
VERTEP_CERTIFICATE_MANAGER_IMAGE=$(resolved_image certificate-manager)
VERTEP_WORKER_IMAGE=$(resolved_image worker)
VERTEP_COMFYUI_IMAGE=$(resolved_image "$comfyui_image_service")
VERTEP_TTS_IMAGE=$(resolved_image tts)
VERTEP_PUBLISHER_WORKER_IMAGE=$(resolved_image publisher-worker)
VERTEP_BACKUP_SERVICE_IMAGE=$(resolved_image backup-service)
VERTEP_POSTGRES_IMAGE=$(resolved_image postgres)
VERTEP_REDIS_IMAGE=$(resolved_image redis)
VERTEP_OLLAMA_IMAGE=$(resolved_image ollama)
VERTEP_MONITORING_IMAGE=$(resolved_image monitoring)
VERTEP_NODE_EXPORTER_IMAGE=$(resolved_image node-exporter)
VERTEP_GRAFANA_IMAGE=$(resolved_image grafana)
VERTEP_LOG_STORE_IMAGE=$(resolved_image log-store)
VERTEP_LOG_COLLECTOR_IMAGE=$(resolved_image log-collector)
VERTEP_SAMBA_IMAGE=$(resolved_image samba)
VERTEP_UPDATE_AGENT_IMAGE=$(resolved_image update-agent)
VERTEP_MONEYPRINTER_IMAGE=$(optional_image moneyprinter)
# The self-test refuses to report ready without an immutable digest, so export the
# digest separately instead of letting it parse the image reference.
VERTEP_MONEYPRINTER_IMAGE_DIGEST=$(jq -r '.images["moneyprinter"].digest // empty' "$manifest_tmp")
VERTEP_STT_IMAGE=$(optional_image stt)
VERTEP_LORA_TRAINER_IMAGE=$(optional_image lora-trainer)
VERTEP_MUSETALK_IMAGE=$(optional_image musetalk)
POSTGRES_PASSWORD=$postgres_password
UPDATE_DATABASE_URL=postgresql://vertep:$postgres_password@127.0.0.1:5432/vertep
SYSTEM_STATE_BACKEND=postgres
REDIS_PASSWORD=$redis_password
GRAFANA_ADMIN_PASSWORD=$grafana_password
JWT_SECRET=$jwt_secret
WORKER_SECRET=$worker_secret
ENCRYPTION_KEY=$encryption_key
INTERNAL_API_KEY=$internal_api_key
SESSION_SECRET=$session_secret
SECRET_STORE_PASSPHRASE_FILE=/run/secrets/secret_store_passphrase
REQUIRE_SECRET_KEY_SEALING=true
NODE_API_TOKEN=$node_api_token
$(if [[ $signed_deployment == false ]]; then
  printf 'NODE_ROLE=%s\nNODE_ADDITIONAL_ROLES=%s' "$NODE_ROLE" "$ADDITIONAL_ROLES"
fi)
NODE_CAPABILITIES=$node_capabilities
NODE_NAME=$(if [[ $NODE_ROLE == worker ]]; then env_value NODE_NAME; else hostname -s | tr '[:upper:]_' '[:lower:]-'; fi)
CORE_URL=${VERTEP_CORE_URL:-$(if [[ $NODE_ROLE == worker ]]; then env_value CORE_URL; fi)}
LAB_PANEL_URL=${VERTEP_LAB_PANEL_URL:-$(env_value LAB_PANEL_URL)}
REGISTRATION_TOKEN=${VERTEP_NODE_TOKEN:-}
CORE_CA_PATH=$(if [[ $NODE_ROLE == worker ]]; then env_value CORE_CA_PATH; fi)
DEMO_MODE=false
SETUP_TOKEN_HASH=$setup_token_hash
SETUP_TOKEN_EXPIRES_AT=$setup_token_expires_at
COOKIE_SECURE=true
CONFIG_ROOT=/data/config
WEB_DOMAIN=$WEB_DOMAIN
WEB_UPDATE_ENABLED=true
VERTEP_UPDATE_SERVER=https://api.github.com/repos/fylypovych/vertep/releases
REQUIRE_ROLLING_COMPATIBILITY=true
REQUIRE_UPDATE_KEY_LIFECYCLE=true
UPDATE_REQUIRE_DISTRIBUTED_FENCE=true
UPDATE_RELEASE_RETENTION=3
GPU_ENABLED=$([[ $gpu_vendor == nvidia || $gpu_vendor == amd ]] && echo true || echo false)
GPU_VENDOR=$gpu_vendor
VERTEP_NVIDIA_DEVICE_DRIVER=$nvidia_device_driver
VERTEP_NVIDIA_DEVICE_ID=$nvidia_device_id
LICENSE_MANAGER_URL=http://license-manager:8093
DISPATCHER_URL=http://dispatcher:8094
SCHEDULER_URL=http://scheduler:8095
CERTIFICATE_MANAGER_URL=http://certificate-manager:8096
BACKUP_URL=http://backup-service:8092
OLLAMA_URL=http://ollama:11434
${DEFAULT_CHARACTER:+DEFAULT_CHARACTER=$DEFAULT_CHARACTER}
EOF
python3 - "$existing_env_tmp" "$env_tmp" "$signed_deployment" <<'PY'
import sys
from pathlib import Path

existing_path, managed_path = map(Path, sys.argv[1:3])
managed = managed_path.read_text(encoding="utf-8").splitlines()
managed_keys = {line.split("=", 1)[0] for line in managed if "=" in line}
if sys.argv[3] == "true":
    managed_keys.update({"NODE_ROLE", "NODE_ADDITIONAL_ROLES"})
existing = existing_path.read_text(encoding="utf-8").splitlines() if existing_path.exists() else []
preserved = [line for line in existing
             if not ("=" in line and line.split("=", 1)[0] in managed_keys)]
managed_path.write_text("\n".join(managed + preserved) + "\n", encoding="utf-8")
PY
chmod 0600 "$env_tmp"
mv -f "$env_tmp" "$INSTALL_ROOT/.env"
rm -f "$existing_env_tmp"
[[ -s "$INSTALL_ROOT/config/secret-store.passphrase" ]] \
  || printf '%s' "$secret_store_passphrase" > "$INSTALL_ROOT/config/secret-store.passphrase"
[[ -s "$INSTALL_ROOT/config/postgres.password" ]] \
  || printf '%s' "$postgres_password" > "$INSTALL_ROOT/config/postgres.password"
[[ -s "$INSTALL_ROOT/config/redis.password" ]] \
  || printf '%s' "$redis_password" > "$INSTALL_ROOT/config/redis.password"
[[ -s "$INSTALL_ROOT/config/backup.key" ]] \
  || printf '%s' "$encryption_key" > "$INSTALL_ROOT/config/backup.key"
[[ -s "$INSTALL_ROOT/config/moneyprinter-api.key" ]] \
  || printf '%s' "$moneyprinter_api_key" > "$INSTALL_ROOT/config/moneyprinter-api.key"
chmod 0600 "$INSTALL_ROOT/config/secret-store.passphrase" "$INSTALL_ROOT/config/postgres.password" \
  "$INSTALL_ROOT/config/redis.password" "$INSTALL_ROOT/config/backup.key" \
  "$INSTALL_ROOT/config/moneyprinter-api.key"
[[ -f "$INSTALL_ROOT/runtime/deployment-plan.py" ]] \
  || curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/deployment-plan.py" -o "$INSTALL_ROOT/runtime/deployment-plan.py"
printf '%s  %s\n' "$planner_sha" "$INSTALL_ROOT/runtime/deployment-plan.py" | sha256sum -c - >/dev/null
if [[ ! -f "$INSTALL_ROOT/config/deployment-plan.json" ]]; then
python3 - "$version" "$INSTALL_ROOT/config/deployment-plan.json" "$signed_deployment" "$NODE_ROLE" "$ADDITIONAL_ROLES" "${role_services[@]}" <<'PY'
import hashlib, json, sys
version, output, signed, role, additional, *services = sys.argv[1:]
plan = {"schema": 1, "role": role, "version": version, "services": services,
        "modules": ["setup_runtime"], "capabilities": []}
if additional:
    plan["additional_roles"] = [r for r in additional.split(",") if r]
if signed == "true" and role == "unassigned":
    del plan["role"]
    plan.update(schema=2, setup_pending=True, system_components=["core"], selected_modules=[])
plan["sha256"] = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
open(output, "w", encoding="utf-8").write(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
PY
fi
# Keep the applied plan aligned when hardware disables a selected module.
if [[ $NODE_ROLE != unassigned ]]; then
python3 - "$applied_plan" "$INSTALL_ROOT/config/node_roles.json" "$INSTALL_ROOT/runtime/deployment-plan.py" \
  "$NODE_ROLE" "$ADDITIONAL_ROLES" <<'PY' || fail "the deployment plan could not be synchronised with the node roles"
import importlib.util, json, sys
path, catalog_path, planner_path, role, additional = sys.argv[1:]
plan = json.load(open(path, encoding="utf-8"))
extras = sorted({item.strip() for item in additional.split(",") if item.strip()})
spec = importlib.util.spec_from_file_location("vertep_deployment_plan", planner_path)
planner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(planner)
options = {}
if hasattr(planner, "deployment_services"):
    from pathlib import Path
    options["inventory"] = planner.deployment_services(Path(catalog_path))
scope = (planner.plan_scope(plan) if hasattr(planner, "plan_scope") else
         (plan.get("role"), plan.get("additional_roles", [])))
if scope[0] != role or sorted(scope[1]) != extras or (options.get("inventory") and plan.get("schema") != 2):
    catalog = (planner.execution_profiles(options.get("inventory")) if hasattr(planner, "execution_profiles") else None)
    if catalog is None:
        catalog = json.load(open(catalog_path, encoding="utf-8"))
    synced = planner.create_plan(catalog, role, plan.get("version") or "", extras,
                                 plan.get("engine_runtimes") or [], **options)
    open(path, "w", encoding="utf-8").write(json.dumps(synced, ensure_ascii=False, indent=2) + "\n")
PY
fi
chmod 0600 "$INSTALL_ROOT/config/deployment-plan.json"
if [[ ! -f "$INSTALL_ROOT/config/secrets.enc.json" \
      && ! -f "$INSTALL_ROOT/config/secret-store.key" \
      && ! -f "$INSTALL_ROOT/config/bootstrap-secrets.json" ]]; then
cat > "$INSTALL_ROOT/config/bootstrap-secrets.json" <<EOF
{"postgres_password":"$postgres_password","redis_password":"$redis_password","grafana_admin_password":"$grafana_password","jwt_secret":"$jwt_secret","worker_secret":"$worker_secret","encryption_key":"$encryption_key","internal_api_key":"$internal_api_key","session_secret":"$session_secret"}
EOF
chmod 0600 "$INSTALL_ROOT/config/bootstrap-secrets.json"
fi
cat > "$INSTALL_ROOT/config/hardware.json" <<EOF
{"architecture":"$arch","ram_mb":$ram_mb,"gpu":{"vendor":"$gpu_vendor","name":"${gpu_name//\"/}","vram_mb":${gpu_vram_mb// /},"driver":"$driver","cuda":"$cuda"},"docker_version":"$(docker --version | sed 's/"//g')"}
EOF
if [[ -f "$INSTALL_ROOT/tls/vertep.key" || -f "$INSTALL_ROOT/tls/vertep.crt" ]]; then
  [[ -f "$INSTALL_ROOT/tls/vertep.key" && -f "$INSTALL_ROOT/tls/vertep.crt" ]] \
    || fail "existing TLS certificate/key pair is incomplete"
else
  openssl req -x509 -newkey rsa:3072 -nodes -days 825 -subj "/CN=${WEB_DOMAIN}" \
    -addext "subjectAltName=$([[ $WEB_DOMAIN =~ ^[0-9.]+$ ]] && echo IP || echo DNS):${WEB_DOMAIN}" \
    -keyout "$INSTALL_ROOT/tls/vertep.key" -out "$INSTALL_ROOT/tls/vertep.crt" >/dev/null 2>&1
fi
chmod 0600 "$INSTALL_ROOT/tls/vertep.key"
if [[ -f "$INSTALL_ROOT/tls/node-ca.key" || -f "$INSTALL_ROOT/tls/node-ca.crt" ]]; then
  [[ -f "$INSTALL_ROOT/tls/node-ca.key" && -f "$INSTALL_ROOT/tls/node-ca.crt" ]] \
    || fail "existing node CA certificate/key pair is incomplete"
else
  openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -subj "/CN=Vertep Installation Node CA" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -keyout "$INSTALL_ROOT/tls/node-ca.key" -out "$INSTALL_ROOT/tls/node-ca.crt" >/dev/null 2>&1
fi
chmod 0600 "$INSTALL_ROOT/tls/node-ca.key"
if [[ ! -f "$INSTALL_ROOT/config/node-ca.crl" ]]; then
  install -d -m 0755 "$INSTALL_ROOT/config"
  crl_work=$(mktemp -d)
  trap 'rm -rf "$crl_work"' RETURN
  touch "$crl_work/index.txt"
  printf '01\n' > "$crl_work/crlnumber"
  cat > "$crl_work/ca.cnf" <<CAEOF
[ca]
default_ca = ca_default
[ca_default]
database = $crl_work/index.txt
crlnumber = $crl_work/crlnumber
default_md = sha256
default_crl_days = 1
CAEOF
  openssl ca -config "$crl_work/ca.cnf" -gencrl \
    -keyfile "$INSTALL_ROOT/tls/node-ca.key" -cert "$INSTALL_ROOT/tls/node-ca.crt" \
    -out "$INSTALL_ROOT/config/node-ca.crl" >/dev/null 2>&1
  chmod 0644 "$INSTALL_ROOT/config/node-ca.crl"
  rm -rf "$crl_work"
  trap - RETURN
fi
# Mount only public revocation material as a directory so the proxy can see
# atomic CRL replacements. Keep the legacy bootstrap path for older runtimes.
install -d -m 0755 "$INSTALL_ROOT/config/node-revocation"
if [[ ! -f "$INSTALL_ROOT/config/node-revocation/node-ca.crl" ]]; then
  install -m 0644 "$INSTALL_ROOT/config/node-ca.crl" "$INSTALL_ROOT/config/node-revocation/node-ca.crl"
fi


progress "Installing privileged update executor"
select_runtime_health_contract
pending_requests=("$INSTALL_ROOT"/config/update/requests/*.json)
if [[ -e "${pending_requests[0]}" ]]; then
  cancelled_dir="$INSTALL_ROOT/config/update/cancelled"
  install -d -m 0700 "$cancelled_dir"
  for request in "${pending_requests[@]}"; do
    mv "$request" "$cancelled_dir/bootstrap-${version}-$(basename "$request")"
  done
  status_tmp=$(mktemp "$INSTALL_ROOT/config/update/.status.XXXXXX")
  jq -n --arg version "$version" '{state:"SUPERSEDED",phase:"NORMAL",action:null,
    request_id:null,message:("Pending update superseded by bootstrap " + $version),
    updated_at:(now|todate),log:[],pending:0}' > "$status_tmp"
  chmod 0600 "$status_tmp"
  mv -f "$status_tmp" "$INSTALL_ROOT/config/update/status.json"
fi
for unit in vertep-update.service vertep-update.path vertep-update-check.service vertep-update.timer \
             "${host_health_units[@]}" \
             vertep-deployment.service vertep-deployment.path \
             vertep-watchdog.service vertep-watchdog.timer \
             vertep-startup-recovery.service; do
  unit_sha=$(jq -er --arg name "$unit" '.files[$name].sha256' "$manifest_tmp")
  if [[ -f "$INSTALL_ROOT/$unit" ]]; then
    cp "$INSTALL_ROOT/$unit" "/tmp/$unit"
  else
    curl -fsS "$DOWNLOAD_ORIGIN/v1/runtime/$version/$unit" -o "/tmp/$unit"
  fi
  printf '%s  %s\n' "$unit_sha" "/tmp/$unit" | sha256sum -c - >/dev/null
  sed "s|@VERTEP_ROOT@|$INSTALL_ROOT|g" "/tmp/$unit" > "/etc/systemd/system/$unit"
  rm -f "/tmp/$unit"
done
systemctl daemon-reload
if [[ ${#host_health_units[@]} -gt 0 ]]; then
  install -d -m 0755 "$INSTALL_ROOT/config/host-health"
  systemctl enable --now vertep-host-health.timer
  systemctl start vertep-host-health.service
fi
# Enable now, but start only after bootstrap has verified and recorded health.
systemctl enable vertep-update.path vertep-update.timer vertep-deployment.path vertep-watchdog.timer
# Startup recovery is a boot-time guard. Running it here would race the initial
# Compose deployment that bootstrap performs immediately below.
systemctl enable vertep-startup-recovery.service

select_bootstrap_health_contract(){
  health_services=("${role_services[@]}")
  bootstrap_health_path=$runtime_health_path
  # An unfinished installation must expose the wizard even when optional roles
  # cannot start. Keep the full gate for updates and legacy signed payloads.
  if [[ $installation_complete == false ]] && grep -q '/api/health/control' "$INSTALL_ROOT/docker-compose.yml"; then
    # Only the bootstrap services this release actually carries (web-ui is new in 0.0.4.11).
    mapfile -t health_services < <(printf '%s\n' "${BOOTSTRAP_SERVICES[@]}" | grep -Fxf <(printf '%s\n' "${role_services[@]}"))
    bootstrap_health_path=/api/health/control
  fi
}
select_bootstrap_health_contract

progress "Starting Vertep $version"
compose=(docker compose --env-file "$INSTALL_ROOT/.env" -f "$INSTALL_ROOT/docker-compose.yml")
[[ $gpu_vendor == amd ]] && compose+=(-f "$INSTALL_ROOT/docker-compose.amd.yml")
[[ $gpu_vendor == nvidia ]] && compose+=(-f "$INSTALL_ROOT/docker-compose.nvidia.yml")
pull_attempt=1
until "${compose[@]}" pull; do
  [[ $pull_attempt -lt 3 ]] || fail "docker compose pull failed after $pull_attempt attempts"
  progress "Compose pull failed (attempt $pull_attempt/3); retrying"
  pull_attempt=$((pull_attempt + 1))
  sleep 10
done
while read -r stale_id stale_name; do
  [[ "$stale_name" =~ ^[0-9a-f]{12}_vertep- ]] || continue
  printf 'Removing stale Compose replacement container %s (%s)\n' "$stale_name" "$stale_id"
  docker rm -f "$stale_id" >/dev/null
done < <(docker ps -a --format '{{.ID}} {{.Names}}')
"${compose[@]}" up -d --remove-orphans "${role_services[@]}"
# `up` only starts the selected services and never stops one whose role was dropped (a
# switched-off gpu role left ComfyUI crash-looping). Remove the containers of services
# that neither the node roles nor the applied plan (it carries the engine runtimes) select.
mapfile -t kept_services < <({ printf '%s\n' "${role_services[@]}"
  jq -r '.services[]?' "$applied_plan" 2>/dev/null || true; } | awk 'NF && !seen[$0]++')
while read -r running_service; do
  [[ -z $running_service ]] && continue
  printf '%s\n' "${kept_services[@]}" | grep -qx "$running_service" && continue
  printf 'VERTEP: removing service %s; no selected role runs it\n' "$running_service" >&2
  "${compose[@]}" rm -sf "$running_service" >/dev/null
done < <("${compose[@]}" ps -a --services 2>/dev/null || true)
if [[ $NODE_ROLE != worker ]]; then
  migrate_id=$("${compose[@]}" ps -aq migrate)
  [[ -n $migrate_id && $(docker inspect -f '{{.State.ExitCode}}' "$migrate_id") -eq 0 ]] \
    || fail "database migration did not complete successfully"
fi
deadline=$((SECONDS+600))
next_health_report=$((SECONDS+30))
progress "Waiting for runtime health checks"
required_services_healthy(){
  local service container_id state health
  for service in "${health_services[@]}"; do
    [[ $service == migrate ]] && continue
    container_id=$("${compose[@]}" ps -q "$service")
    if [[ -z $container_id ]]; then
      echo "HEALTH CHECK: service $service is not running (no container)" >&2
      return 1
    fi
    read -r state health < <(docker inspect -f \
      '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' \
      "$container_id")
    if [[ $state != running || ( $health != healthy && $health != none ) ]]; then
      echo "HEALTH CHECK: service $service state=$state health=$health" >&2
      if [[ $state == "restarting" ]]; then
        echo "HEALTH CHECK: service $service is restarting, last logs:" >&2
        docker logs --tail 20 "$container_id" >&2 || true
      fi
      return 1
    fi
  done
}
until required_services_healthy \
  && { [[ $NODE_ROLE == worker ]] || curl -kfsS "https://127.0.0.1:8443$bootstrap_health_path" >/dev/null; }; do
  (( SECONDS < deadline )) || { "${compose[@]}" ps; fail "runtime health check timed out"; }
  if (( SECONDS >= next_health_report )); then
    "${compose[@]}" ps
    next_health_report=$((SECONDS+30))
  fi
  sleep 5
done
inventory_rows=$(mktemp)
for service in "${role_services[@]}"; do
  container_id=$("${compose[@]}" ps -q "$service")
  [[ -n $container_id ]] || continue
  docker inspect "$container_id" | jq --arg service "$service" '.[0] | {
    service:$service,image:.Config.Image,image_digest:.Image,
    state:.State.Status,health:(.State.Health.Status // "")}' >> "$inventory_rows"
done
jq -s --arg version "$version" --arg role "$NODE_ROLE" --argjson services "$(printf '%s\n' "${role_services[@]}" | jq -R . | jq -s .)" \
  '{schema:1,version:$version,role:$role,generated_at:(now|todate),services:$services,containers:.}' \
  "$inventory_rows" > "$INSTALL_ROOT/config/runtime-inventory.json"
rm -f "$inventory_rows"
chmod 0600 "$INSTALL_ROOT/config/runtime-inventory.json"
if [[ $installation_complete == true ]]; then
  installation_tmp=$(mktemp "$INSTALL_ROOT/config/.installation.XXXXXX")
  jq --arg version "$version" --slurpfile runtime "$INSTALL_ROOT/config/runtime-inventory.json" \
    '.version = $version | .runtime = $runtime[0]' \
    "$INSTALL_ROOT/config/installation.json" > "$installation_tmp"
  chmod 0600 "$installation_tmp"
  mv -f "$installation_tmp" "$INSTALL_ROOT/config/installation.json"
fi
systemctl enable --now vertep-update.path vertep-update.timer vertep-deployment.path vertep-watchdog.timer
# #517: the runtime is healthy, so this version counts as installed; old Vertep images outside
# the last three successful versions are removed (best effort, never fails the bootstrap).
if [[ -f "$INSTALL_ROOT/scripts/prune-images.py" ]]; then
  python3 "$INSTALL_ROOT/scripts/prune-images.py" record --root "$INSTALL_ROOT" --version "$version" >/dev/null 2>&1 \
    && python3 "$INSTALL_ROOT/scripts/prune-images.py" prune --root "$INSTALL_ROOT" \
      --keep "${VERTEP_IMAGE_KEEP_VERSIONS:-3}" 2>/dev/null || true
fi
if [[ -f "$INSTALL_ROOT/scripts/remove-vertep.py" ]]; then
  python3 "$INSTALL_ROOT/scripts/remove-vertep.py" --root "$INSTALL_ROOT" --record
fi
mapfile -t ui_bases < <(ui_base_urls)
ui_path="/"
[[ $installation_complete == true ]] || ui_path="/setup?token=$setup_token"
if [[ $installation_complete == true ]]; then
  printf '\nVertep is healthy and up to date.\n'
else
  printf '\nVertep Setup is ready.\n'
fi
setup_url=""
if ((${#ui_bases[@]} == 1)); then
  setup_url="${ui_bases[0]%/}$ui_path"
  if [[ $installation_complete == true ]]; then
    printf 'Open %s in your browser.\n' "$setup_url"
  else
    printf 'Open %s in your browser to complete the First Run Wizard.\n' "$setup_url"
  fi
elif ((${#ui_bases[@]} > 1)); then
  printf 'This server has several network addresses. Open the one your browser can reach:\n'
  for base in "${ui_bases[@]}"; do
    printf '  %s%s\n' "${base%/}" "$ui_path"
  done
  printf 'Set PUBLIC_URL in %s/.env to show one address.\n' "$INSTALL_ROOT"
else
  printf 'Could not determine the server address. Open https://<server-address>:8443%s in your browser.\n' "$ui_path"
fi
if [[ -n $setup_url ]]; then
  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$setup_url" >/dev/null 2>&1 || true
  elif command -v open >/dev/null 2>&1; then
    open "$setup_url" >/dev/null 2>&1 || true
  fi
fi
[[ -z $setup_token ]] || printf 'Setup code (if needed): %s\n' "$setup_token"
exit 0
}
