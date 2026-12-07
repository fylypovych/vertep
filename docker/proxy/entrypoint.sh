#!/bin/sh
set -eu

envsubst '$WEB_DOMAIN' \
  < /etc/nginx/conf.d/default.conf.template \
  > /etc/nginx/conf.d/default.conf

configuration_checksum() {
  sha256sum /etc/vertep/revocation/node-ca.crl /etc/vertep/tls/vertep.crt
}

last_checksum=$(configuration_checksum)
(
  while sleep 5; do
    if current_checksum=$(configuration_checksum) && [ "$current_checksum" != "$last_checksum" ]; then
      if nginx -t && nginx -s reload; then
        last_checksum=$current_checksum
      fi
    fi
  done
) &

exec nginx -g 'daemon off;'
