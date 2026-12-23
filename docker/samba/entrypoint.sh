#!/bin/sh
# #573: serves /vertep_share as \\<host>\vertep_share. CORE writes the state to
# /data/config/samba (read-only here): settings.json, smbpasswd, usermap and views.
# Each user gets its own view /views/<unix>: administrators the allowed non-system roots with full
# write and delete (owner decision 12.12.2026), moderators read-only links to the
# folders of their brands only.
# Secrets never live in the share.
set -eu
CONF=/data/config/samba
SHARE=/share
GROUP=vertepshare
GID=1500
ALLOW=${SMB_HOSTS_ALLOW:-10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 127.0.0.1}

addgroup -g "$GID" "$GROUP" 2>/dev/null || true
mkdir -p "$SHARE/inbox" "$SHARE/library" /views /var/lib/samba/private /run/samba /var/cache/samba /var/log/samba
# Older bootstraps left these parents 0700 (umask 077); views must traverse them.
for dir in library knowledge ai ai/models tmp_work inbox; do if [ -d "$SHARE/$dir" ] && [ ! -L "$SHARE/$dir" ]; then chmod 0755 "$SHARE/$dir"; fi; done
chmod 0755 "$SHARE" "$SHARE/library"
chgrp "$GROUP" "$SHARE/inbox"
chmod 2775 "$SHARE/inbox"

# Only model data belongs in the shared Ollama directory. Remove obsolete
# credentials before starting smbd, without traversing share symlinks.
for model_parent in "$SHARE/models" "$SHARE/ai/models"; do
  [ ! -L "$model_parent" ] && [ ! -L "$model_parent/ollama" ] && [ ! -L "$SHARE/ai" ] || continue
  for model_dir in "$model_parent/ollama" "$model_parent/ollama/models"; do
    [ -d "$model_dir" ] && [ ! -L "$model_dir" ] || continue
    for legacy_key in "$model_dir"/id_ed25519*; do
      if [ -f "$legacy_key" ] || [ -L "$legacy_key" ]; then
        rm -f -- "$legacy_key"
      fi
    done
  done
done

cat > /etc/samba/smb.conf <<EOF
[global]
   server role = standalone server
   server string = Vertep
   workgroup = WORKGROUP
   map to guest = Never
   restrict anonymous = 2
   server min protocol = SMB2_10
   smb encrypt = desired
   hosts allow = $ALLOW
   hosts deny = 0.0.0.0/0
   username map = /etc/samba/usermap
   load printers = no
   printing = bsd
   printcap name = /dev/null
   disable spoolss = yes
   disable netbios = yes
   unix extensions = no
   smb ports = 445
   log file = /dev/stdout
   log level = 1
[vertep_share]
   # %u is the unix account after the username map; views are root-owned.
   path = /views/%u
   wide links = yes
   browseable = yes
   read only = yes
   guest ok = no
   valid users = @$GROUP
   force group = $GROUP
   create mask = 0664
   directory mask = 2775
   veto files = /.vertep/id_ed25519*/
   hide dot files = yes
   include = /etc/samba/admins.conf
EOF
: > /etc/samba/admins.conf

# The share is read-only; administrators (the accounts whose view is the whole
# allowed roots, "." marker in views) write and delete via admin users.
sync_users() {
  : > /etc/samba/usermap
  if [ -f "$CONF/usermap" ]; then cat "$CONF/usermap" > /etc/samba/usermap; fi
  build_views
  admins=$(awk '$2 == "." { printf "%s ", $1 }' "$CONF/views" 2>/dev/null)
  if [ -n "$admins" ]; then
    printf '   admin users = %s\n   write list = %s\n' "$admins" "$admins"
  fi > /etc/samba/admins.conf
  rm -f /var/lib/samba/private/passdb.tdb
  if [ -s "$CONF/smbpasswd" ]; then
    while IFS=: read -r name uid _rest; do
      [ -n "$name" ] || continue
      id "$name" >/dev/null 2>&1 || adduser -D -H -s /sbin/nologin -G "$GROUP" -u "$uid" "$name"
    done < "$CONF/smbpasswd"
    pdbedit -i "smbpasswd:$CONF/smbpasswd" -e tdbsam >/dev/null || echo "vertep-samba: passdb import failed" >&2
  fi
  return 0
}

build_views() {
  rm -rf /views && mkdir -p /views
  [ -f "$CONF/views" ] || return 0
  while read -r name link target; do
    [ -n "$name" ] || continue
    if [ "$link" = "." ]; then
      # Never expose system/ or the share root itself. Accept old admin marker
      # as well so pre-upgrade saved views cannot reintroduce a broad share.
      mkdir -p "/views/$name"
      for permitted in library knowledge ai tmp_work inbox; do
        [ -d "$SHARE/$permitted" ] && [ ! -L "$SHARE/$permitted" ] || continue
        ln -sfn "$SHARE/$permitted" "/views/$name/$permitted"
      done
      continue
    fi
    case "$link/$target" in */../*|../*|*/..|/*) continue ;; esac  # never leave the share
    if [ "$link" = "library" ] && [ "$target" = "-" ]; then
      mkdir -p "/views/$name/library"
      continue
    fi
    # Only a single registered brand directory may appear in a moderator view.
    case "$link" in library/*) ;; *) continue ;; esac
    [ "$link" = "$target" ] || continue
    case "${link#library/}" in ""|*/*) continue ;; esac
    [ ! -L "$SHARE/$target" ] || continue
    mkdir -p "/views/$name/$(dirname "$link")"
    ln -sfn "$SHARE/$target" "/views/$name/$link"
  done < "$CONF/views"
  for name in $(cut -d: -f1 "$CONF/smbpasswd" 2>/dev/null); do mkdir -p "/views/$name"; done
  return 0
}

enabled() { grep -q '"enabled": *true' "$CONF/settings.json" 2>/dev/null; }

set +e  # the watch loop must outlive a missing or half-written state file
state=""
pid=""
stop_smbd() {
  if [ -n "$pid" ]; then kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; pid=""; fi
}
while true; do
  current=$(cat "$CONF/settings.json" "$CONF/smbpasswd" "$CONF/usermap" "$CONF/views" 2>/dev/null | md5sum)
  if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
    pid=""
    state=""  # smbd stopped on its own: start it again
  fi
  if [ "$current" != "$state" ]; then
    state=$current
    # A fresh passdb is only read by a fresh smbd, so every change restarts it.
    stop_smbd
    sync_users
    if enabled; then
      smbd --foreground & pid=$!
    fi
  fi
  touch /tmp/vertep-samba.alive
  sleep 5
done
