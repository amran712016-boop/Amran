#!/bin/sh
# part.sh <file>: makes a second part for the app Probe. The Play Store delivers most apps in several files, and an app that
# is copied without all of them would not start.
set -e
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
tools=$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)
cat > "$work/AndroidManifest.xml" <<XML
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="app.hatif.probe" android:versionCode="1"
    split="config.trial" configForSplit="">
    <application android:hasCode="false" />
</manifest>
XML
"$tools/aapt2" link --manifest "$work/AndroidManifest.xml" -I "$ANDROID_HOME/platforms/android-36/android.jar" -o "$1"
"$tools/apksigner" sign --ks ~/.android/debug.keystore --ks-pass pass:android --min-sdk-version 28 --v4-signing-enabled false "$1"
