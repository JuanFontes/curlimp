#!/bin/sh
# Assemble a scratch filesystem from the Wolfi runtime and the source-built CLI.
set -eu
root=${1:?Usage: package-minimal.sh absolute-output-directory}
case "$root" in /*) ;; *) echo 'Output directory must be absolute' >&2; exit 2 ;; esac
[ ! -e "$root" ] || { echo 'Use a fresh output directory' >&2; exit 2; }
. /etc/os-release
[ "$ID:$VERSION_ID" = wolfi:20230201 ] || { echo 'Review runtime distribution mapping' >&2; exit 1; }
mkdir -p "$root/usr/local/bin" "$root/usr/share/licenses" "$root/opt" "$root/etc/ssl" "$root/tmp" "$root/work"
chmod 1777 "$root/tmp"
cp -a /usr/local/bin/curlimp "$root/usr/local/bin/"
mkdir -p "$root/usr/local/share/zsh/site-functions"
cp /usr/local/share/zsh/site-functions/_curlimp "$root/usr/local/share/zsh/site-functions/"
cp -a /opt/native "$root/opt/"
cp /runtime-refresh.txt "$root/opt/native/runtime-refresh.txt"

# The ELF interpreter paths used by the Debian-built CLI resolve into Wolfi's merged /usr.
mkdir -p "$root/usr/lib/locale/C.utf8"
ln -s usr/lib "$root/lib"
case "$(apk --print-arch)" in
  aarch64) loader=/usr/lib/ld-linux-aarch64.so.1 ;;
  x86_64) loader=/usr/lib/ld-linux-x86-64.so.2; ln -s usr/lib "$root/lib64" ;;
  *) echo 'Unsupported runtime architecture' >&2; exit 1 ;;
esac
# Use an explicit list so a new dependency needs a package and license review.
set -- "$loader" /usr/lib/libc.so.6 /usr/lib/libm.so.6 /usr/lib/libgcc_s.so.1 /usr/lib/libstdc++.so.6
cp -L "$@" "$root/usr/lib/"
cp -L /usr/lib/locale/C.utf8/LC_CTYPE "$root/usr/lib/locale/C.utf8/"
cp -a /etc/nsswitch.conf "$root/etc/"
cp -a /etc/ssl/cert.pem /etc/ssl/certs "$root/etc/ssl/"
cp -a /usr/share/ca-certificates "$root/usr/share/"
cp -a /usr/share/licenses/curlimp /usr/share/licenses/wolfi "$root/usr/share/licenses/"

# Bind the SBOM to the installed owners of the shipped files. Include the
# dereferenced C++ library as well as its SONAME and the CA link targets.
apk info --who-owns "$@" "$(readlink -f /usr/lib/libstdc++.so.6)" \
  /usr/lib/locale/C.utf8/LC_CTYPE /etc/nsswitch.conf /etc/ssl/certs/ca-certificates.crt \
  /etc/ssl/cert.pem /etc/ssl/certs/ca-bundle.crt /usr/share/ca-certificates/mozilla/*.crt > /tmp/runtime-owners
# APK records use P for package, V for version and o for source package.
awk -F: '
  /^P:/ { name=$2 }
  /^V:/ { version=$2 }
  /^o:/ { print name "-" version, name, version, $2 }
' /lib/apk/db/installed > /tmp/runtime-installed
awk '
  NR == FNR { package[$1]=$2 " " $3 " " $4; next }
  !($NF in package) { print "Unknown runtime owner: " $0 > "/dev/stderr"; exit 1 }
  !seen[$NF]++ { print package[$NF] }
' /tmp/runtime-installed /tmp/runtime-owners > /tmp/runtime-packages
test "$(wc -l < /tmp/runtime-packages)" -eq 8
LC_ALL=C sort /tmp/runtime-packages > "$root/opt/native/runtime-packages.txt"

# Resolve dependencies inside the actual rootfs without falling back to the builder.
chroot "$root" "$loader" --list /usr/local/bin/curlimp > "$root/opt/native/runtime-libraries.txt"
chroot "$root" /usr/local/bin/curlimp --version
chroot "$root" /usr/local/bin/curlimp --list-profiles > /dev/null
