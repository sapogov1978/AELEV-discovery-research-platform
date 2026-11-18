#!/bin/sh
# Test fixture only; production server identity belongs to the infrastructure.
set -eu
umask 077
source_directory=/run/secrets/database-server-source
target_directory=/run/secrets/database-server
for name in ca.crt server.crt server.key; do
    test -s "$source_directory/$name"
    test ! -L "$source_directory/$name"
done
for name in ca.crt server.crt server.key; do
    cp "$source_directory/$name" "$target_directory/$name.next"
    chown postgres:postgres "$target_directory/$name.next"
    chmod 0600 "$target_directory/$name.next"
done
chown postgres:postgres "$target_directory"
chmod 0700 "$target_directory"
for name in ca.crt server.crt server.key; do
    mv -f "$target_directory/$name.next" "$target_directory/$name"
done
