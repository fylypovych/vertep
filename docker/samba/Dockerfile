# #573: SMB access to /vertep_share with Web UI credentials (owner decision 04.12.2026).
FROM alpine:3.20
RUN apk add --no-cache samba-server samba-common-tools tini
COPY docker/samba/entrypoint.sh /usr/local/bin/vertep-samba.sh
RUN chmod 0755 /usr/local/bin/vertep-samba.sh
EXPOSE 445
ENTRYPOINT ["/sbin/tini", "--", "/usr/local/bin/vertep-samba.sh"]
