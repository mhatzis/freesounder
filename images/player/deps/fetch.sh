#!/bin/bash
# Download and verify the pinned third-party debs/binaries for the image.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=versions.env
source "$HERE/versions.env"
CACHE=${DEPS_CACHE:-$HERE/../.cache/deps}
mkdir -p "$CACHE/airplay2"
fetch() {
	local url=$1 file=$2 sha=$3
	if [[ ! -f "$CACHE/$file" ]] || ! echo "$sha  $CACHE/$file" | sha256sum -c --quiet - 2>/dev/null; then
		curl -fsSL -o "$CACHE/$file.part" "$url"
		mv "$CACHE/$file.part" "$CACHE/$file"
	fi
	echo "$sha  $CACHE/$file" | sha256sum -c --quiet -
	echo "ok $file"
}
# upmpdcli's author replaces old builds in his repository (0.6.21: libupnpp17
# 1.0.4 vanished and the image build failed). If a pinned file is gone, take
# the current build of the same package from the repository's index, trusting
# it through the signed InRelease (key pinned by fingerprint in versions.env).
UPMPDCLI_INDEX=""
upmpdcli_index() {
	[[ -n "$UPMPDCLI_INDEX" ]] && return 0
	local tmp
	tmp=$(mktemp -d)
	export GNUPGHOME="$tmp/gnupg"
	install -d -m 0700 "$GNUPGHOME"
	if [[ -n "${UPMPDCLI_KEYRING:-}" ]]; then # tests
		cp "$UPMPDCLI_KEYRING" "$tmp/key.gpg"
	else
		gpg --batch --quiet --keyserver hkps://keyserver.ubuntu.com --recv-keys "$UPMPDCLI_KEY"
		gpg --batch --quiet --export "$UPMPDCLI_KEY" > "$tmp/key.gpg"
	fi
	curl -fsSL -o "$tmp/InRelease" "$UPMPDCLI_BASE/dists/$UPMPDCLI_DIST/InRelease"
	gpgv --keyring "$tmp/key.gpg" --output "$tmp/Release" "$tmp/InRelease"
	local entry hash name
	for name in main/binary-arm64/Packages main/binary-arm64/Packages.gz main/binary-arm64/Packages.xz; do
		entry=$(awk -v n="$name" '/^SHA256:/{s=1;next} /^[^ ]/{s=0} s && $3==n {print $1; exit}' "$tmp/Release")
		[[ -n "$entry" ]] || continue
		hash=$entry
		curl -fsSL -o "$tmp/idx" "$UPMPDCLI_BASE/dists/$UPMPDCLI_DIST/$name"
		echo "$hash  $tmp/idx" | sha256sum -c --quiet -
		case "$name" in
		*.gz) gzip -dc "$tmp/idx" > "$tmp/Packages" ;;
		*.xz) xz -dc "$tmp/idx" > "$tmp/Packages" ;;
		*) mv "$tmp/idx" "$tmp/Packages" ;;
		esac
		UPMPDCLI_INDEX="$tmp/Packages"
		return 0
	done
	echo "No arm64 package index in $UPMPDCLI_BASE ($UPMPDCLI_DIST)" >&2
	return 1
}
# fetch_upmpdcli <package> <pinned file> <pinned path> <pinned sha256>
fetch_upmpdcli() {
	local pkg=$1 file=$2 path=$3 sha=$4
	if curl -fsLI -o /dev/null "$UPMPDCLI_BASE/$path/${file//\~/%7E}"; then
		fetch "$UPMPDCLI_BASE/$path/${file//\~/%7E}" "$file" "$sha"
		return
	fi
	echo "warn: $file is gone from the upmpdcli repository; taking the current $pkg" >&2
	upmpdcli_index
	# Newest version of exactly this package (the index lists newest last).
	local stanza filename newsha
	stanza=$(awk -v p="$pkg" 'BEGIN{RS="";FS="\n"} {for(i=1;i<=NF;i++) if($i=="Package: " p){last=$0}} END{print last}' "$UPMPDCLI_INDEX")
	filename=$(sed -n 's/^Filename: //p' <<<"$stanza")
	newsha=$(sed -n 's/^SHA256: //p' <<<"$stanza")
	if [[ -z "$filename" || -z "$newsha" ]]; then
		echo "error: $pkg is not in the upmpdcli repository index" >&2
		return 1
	fi
	echo "  using $(basename "$filename") (sha256 $newsha)"
	# Saved under the pinned name: the stage scripts install it by glob.
	fetch "$UPMPDCLI_BASE/${filename//\~/%7E}" "$file" "$newsha"
}

SNAP=https://github.com/snapcast/snapcast/releases/download/v${SNAPCAST_VERSION}
fetch "$SNAP/$SNAPSERVER_DEB" "$SNAPSERVER_DEB" "$SNAPSERVER_SHA256"
fetch "$SNAP/$SNAPCLIENT_DEB" "$SNAPCLIENT_DEB" "$SNAPCLIENT_SHA256"
fetch "https://github.com/devgianlu/go-librespot/releases/download/v${GO_LIBRESPOT_VERSION}/$GO_LIBRESPOT_TGZ" \
	"$GO_LIBRESPOT_TGZ" "$GO_LIBRESPOT_SHA256"
fetch_upmpdcli upmpdcli "$UPMPDCLI_DEB" "$UPMPDCLI_PATH" "$UPMPDCLI_SHA256"
fetch_upmpdcli libupnpp17 "$LIBUPNPP_DEB" "$LIBUPNPP_PATH" "$LIBUPNPP_SHA256"
fetch_upmpdcli libnpupnp13 "$LIBNPUPNP_DEB" "$LIBNPUPNP_PATH" "$LIBNPUPNP_SHA256"
if [[ -n "${AIRPLAY2_RUN_ID:-}" ]] && ! ls "$CACHE/airplay2/"shairport-sync_*.deb >/dev/null 2>&1; then
	gh run download "$AIRPLAY2_RUN_ID" -n airplay2-trixie-arm64 -D "$CACHE/airplay2"
fi
ls -l "$CACHE" "$CACHE/airplay2"
