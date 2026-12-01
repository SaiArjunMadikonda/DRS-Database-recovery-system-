#!/bin/sh
# One-off restore entrypoint. Runs as the postgres user against an EMPTY,
# dedicated restore volume. PostgreSQL refuses to start on a data directory
# that is group/world writable, so tighten it before pgBackRest writes files.
set -eu
chmod 700 /var/lib/postgresql/data
exec pgbackrest "$@"
