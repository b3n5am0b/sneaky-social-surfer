#!/bin/sh
# Prepare the shared volume, then drop privileges.
#
# A named Docker volume is created root-owned, so the directories and their
# permissions are fixed here rather than in the image: the cookie directory in
# particular must end up 0700 whatever umask the host had.
set -eu

mkdir -p /data/vault/media /data/vault/cookies
chown -R surfer:surfer /data
chmod 700 /data/vault/cookies

exec setpriv --reuid=surfer --regid=surfer --init-groups "$@"
