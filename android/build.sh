#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
sdk="${ANDROID_HOME:-$HOME/Android/Sdk}"
if [[ -z "${JAVA_HOME:-}" ]]; then
  for jdk in "$HOME"/.gradle/jdks/*21*; do
    if [[ -x "$jdk/bin/javac" ]]; then export JAVA_HOME="$jdk"; break; fi
  done
fi
export PATH="${JAVA_HOME:+$JAVA_HOME/bin:}$sdk/build-tools/37.0.0:$PATH"
jar="$sdk/platforms/android-37.0/android.jar"
mkdir -p .artifacts
tmp=$(mktemp -d .artifacts/android.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/classes" "$tmp/dex"
aapt2 compile --dir android/res -o "$tmp/res.zip"
aapt2 link -I "$jar" -o "$tmp/raw.apk" --java "$tmp" --manifest android/AndroidManifest.xml "$tmp/res.zip"
javac --release 8 -classpath "$jar" -d "$tmp/classes" android/*.java "$tmp/io/conway/companion/R.java"
d8 --lib "$jar" --min-api 26 --output "$tmp/dex" "$tmp"/classes/io/conway/companion/*.class
(cd "$tmp/dex"; zip -q -0 ../raw.apk classes.dex)
zipalign -f 4 "$tmp/raw.apk" "$tmp/app.apk"
key=.artifacts/companion-dev.jks
if [[ ! -e "$key" ]]; then
  (umask 077; keytool -genkeypair -alias preview -keyalg RSA -keysize 3072 -storepass android -keypass android -keystore "$key" -validity 10000 -dname 'CN=Conway Local Preview')
fi
apksigner sign --ks "$key" --ks-pass pass:android --out "$tmp/Conway.apk" "$tmp/app.apk"
apksigner verify --verbose "$tmp/Conway.apk"
mv "$tmp/Conway.apk" android/Conway.apk
