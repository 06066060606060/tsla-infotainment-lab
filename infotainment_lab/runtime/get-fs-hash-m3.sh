#!/bin/sh
# Native lab equivalent of the firmware helper. Quote paths and use host tools.
# The media indexer uses this directory-name hash as its library identity.
[ "$#" -eq 1 ] || exit 2
cd -- "$1" || exit 1
/usr/bin/find . | /usr/bin/md5sum | /usr/bin/awk '{ print $1 }'
