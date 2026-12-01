# PostgreSQL 16 + pgBackRest image used for BOTH the demo primary and the
# isolated restore instance. Pinned to 16 because PGDATA layout differs in 18.
FROM postgres:16-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends pgbackrest \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /var/lib/pgbackrest /var/log/pgbackrest /tmp/pgbackrest /etc/pgbackrest \
 && chown -R postgres:postgres /var/lib/pgbackrest /var/log/pgbackrest /tmp/pgbackrest \
 && chmod 750 /var/lib/pgbackrest

COPY pgbackrest.conf /etc/pgbackrest/pgbackrest.conf
COPY lab-restore.sh /usr/local/bin/lab-restore.sh
RUN chmod 755 /usr/local/bin/lab-restore.sh && chmod 644 /etc/pgbackrest/pgbackrest.conf
