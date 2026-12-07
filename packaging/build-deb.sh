#!/bin/bash
set -euo pipefail

root=$(cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"

mode=${1:-binary}
case "$mode" in
    binary) build_flags=(-b -us -uc) ;;
    source) build_flags=(-S -us -uc) ;;
    *) printf 'Usage: %s [binary|source]\n' "$0" >&2; exit 2 ;;
esac

name=smeni-layout
version=$(python3 -B -m smeni_layout --version)
version=${version##* }
debian_version=$(dpkg-parsechangelog --show-field Version)
if [[ ${debian_version%-*} != "$version" ]]; then
    printf 'Version mismatch between the application and debian/changelog\n' >&2
    exit 1
fi

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
orig=${name}_${version}.orig.tar.gz
epoch=$(dpkg-parsechangelog --show-field Timestamp)
sources=(README.md pyproject.toml smeni_layout tests packaging)
if [[ -f LICENSE ]]; then
    sources+=(LICENSE)
fi
tar --sort=name --mtime="@$epoch" --owner=0 --group=0 --numeric-owner \
    --exclude=__pycache__ --exclude='*.pyc' \
    --transform="s,^,$name-$version/," \
    -cf - "${sources[@]}" |
    gzip -n > "$work/$orig"
tar -xf "$work/$orig" -C "$work"
source_dir=$work/$name-$version
mkdir "$source_dir/debian"
cp debian/{changelog,control,copyright,rules} "$source_dir/debian/"
cp -r debian/source "$source_dir/debian/"

if [[ ${SMENI_LAYOUT_USE_LOCAL_GI:-0} == 1 ]]; then
    # The user installer can stage IBus GObject bindings without changing the host.
    /usr/bin/python3 -c 'import gi; gi.require_version("IBus", "1.0"); from gi.repository import IBus'
    build_flags+=(-d)
fi

(cd "$source_dir" && dpkg-buildpackage "${build_flags[@]}")
mkdir -p "$root/dist"
for artifact in "$work"/${name}_*; do
    cp -- "$artifact" "$root/dist/"
done
