#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
version=$(./run --version)
name=Conway-$version
mkdir -p dist
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
mkdir -p "$stage/$name/"{conway,tests,previews}
cp -R android "$stage/$name/"
cp android/Conway.apk "dist/$name.apk"
cp README.md install.sh pack.sh run "$stage/$name/"
cp -R conway/*.py conway/assets "$stage/$name/conway/"
cp tests/*.py "$stage/$name/tests/"
cp previews/*.png "$stage/$name/previews/"
tar -czf "dist/$name-source.tar.gz" -C "$stage" "$name"
mkdir "$stage/$name/vendor"
file=scrcpy-linux-x86_64-v5.1.tar.gz
if [[ -f "vendor/$file" ]]; then
    cp "vendor/$file" "$stage/$name/vendor/"
else
    curl -fsSL --proto '=https' --retry 2 "https://github.com/Genymobile/scrcpy/releases/download/v5.1/$file" -o "$stage/$name/vendor/$file"
fi
printf '%s  %s\n' 2baf9aa7ce484f23fea9acde48dc9d339a271c04ba36df301a6741ffa96e769e "$stage/$name/vendor/$file" | sha256sum --check -
tar -czf "dist/$name-linux-x86_64.tar.gz" -C "$stage" "$name"
(cd dist && sha256sum "$name.apk" "$name"-*.tar.gz > "$name-SHA256SUMS")
