#!/usr/bin/env bash
# User-local install. No system service, root access or phone changes.
set -euo pipefail
cd -- "$(dirname -- "$0")"
dest="${XDG_DATA_HOME:-$HOME/.local/share}"
target="$dest/conway"
bin="$HOME/.local/bin"
app=io.conway.Mirror
archive=scrcpy-linux-x86_64-v5.1.tar.gz
digest=2baf9aa7ce484f23fea9acde48dc9d339a271c04ba36df301a6741ffa96e769e
mode="${1:-auto}"
case "$mode" in
    auto|--system-tools) ;;
    *) echo "Usage: ./install.sh [--system-tools]" >&2; exit 2 ;;
esac
if ! /usr/bin/python3 -I -c 'import sys, gi; assert sys.version_info >= (3, 9); gi.require_version("Gtk", "4.0"); from gi.repository import Gtk; assert Gtk.get_minor_version() >= 8'; then
    echo 'Install Python 3.9+, Python GObject and GTK 4.8 or newer. See README.md for distro commands.' >&2
    exit 1
fi
mkdir -p "$dest/applications" "$dest/icons/hicolor/scalable/apps" "$bin"
if [[ -e "$bin/conway" && ! -L "$bin/conway" ]] || [[ -L "$bin/conway" && "$(readlink "$bin/conway")" != "$target/run" ]]; then
    echo "A different program already owns $bin/conway. Leaving it untouched." >&2
    exit 1
fi
if [[ -e "$target" && ! -f "$target/.conway-install" ]]; then
    echo "Unexpected directory at $target. Leaving it untouched." >&2
    exit 1
fi
stage=$(mktemp -d "$dest/.conway-stage.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
mkdir -p "$stage/app/conway" "$stage/app/android"
cp android/Conway.apk "$stage/app/android/"
cp -R conway/*.py conway/assets "$stage/app/conway/"
cp run README.md "$stage/app/"
cp -R previews "$stage/app/"
touch "$stage/app/.conway-install"
if [[ "$mode" == auto && $(uname -m) == x86_64 ]]; then
    file="$PWD/vendor/$archive"
    if [[ ! -f "$file" ]]; then
        file="$stage/$archive"
        curl --fail --show-error --location --retry 2 --proto '=https' \
            "https://github.com/Genymobile/scrcpy/releases/download/v5.1/$archive" -o "$file"
    fi
    printf '%s  %s\n' "$digest" "$file" | sha256sum --check -
    mkdir "$stage/app/runtime"
    tar -xzf "$file" -C "$stage/app/runtime" --strip-components=1
    "$stage/app/runtime/adb" version
    "$stage/app/runtime/scrcpy" --version
else
    if ! command -v adb || ! command -v scrcpy; then
        echo 'Install recent Android platform tools and scrcpy 3.1 or newer on PATH.' >&2
        exit 1
    fi
    adb version
    scrcpy --version
fi
"$stage/app/run" --version
if [[ -d "$target" ]]; then mv "$target" "$stage/previous"; fi
if ! mv "$stage/app" "$target"; then
    if [[ -d "$stage/previous" ]]; then mv "$stage/previous" "$target"; fi
    exit 1
fi
ln -sfn "$target/run" "$bin/conway"
install -m644 conway/assets/conway.svg "$dest/icons/hicolor/scalable/apps/$app.svg"
mkdir -p "$dest/icons/hicolor/256x256/apps"
install -m644 conway/assets/scrcpy.png "$dest/icons/hicolor/256x256/apps/$app.png"
touch "$dest/icons/hicolor"
if command -v gtk4-update-icon-cache >/dev/null; then
    gtk4-update-icon-cache -qtf "$dest/icons/hicolor" || true
fi
cat > "$dest/applications/$app.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Conway
Comment=Mirror and control Android over Wi-Fi or USB
Exec="$target/run"
Icon=$app
StartupWMClass=$app
Categories=Utility;
Keywords=Android;Phone;Mirror;Wireless;USB;
Terminal=false
EOF
if command -v update-desktop-database >/dev/null; then update-desktop-database "$dest/applications" || true; fi
printf 'Open Conway from Applications or run %s/conway\n' "$bin"
