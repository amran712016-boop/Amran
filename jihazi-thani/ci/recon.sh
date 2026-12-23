#!/bin/bash
# Writes down the public shape of the libraries we use, so the code can be written against the real thing.
set -x
mkdir -p ci/out && cd ci/out
curl -sSfLo libadb.aar https://jitpack.io/com/github/MuntashirAkon/libadb-android/3.1.1/libadb-android-3.1.1.aar
curl -sSfLo libadb.pom https://jitpack.io/com/github/MuntashirAkon/libadb-android/3.1.1/libadb-android-3.1.1.pom
mkdir -p x && cd x && unzip -qo ../libadb.aar && unzip -l classes.jar | awk '{print $4}' > ../libadb-classes.txt
for c in AbsAdbConnectionManager AdbConnection AdbStream AdbInputStream AdbOutputStream PRNGFixes LocalServices AdbPairingRequiredException AdbAuthenticationFailedException android.AdbMdns android.AndroidUtils PairingConnectionCtx PairingAuthCtx SslUtils KeyPair StringCompat; do
  javap -p -cp classes.jar io.github.muntashirakon.adb.$c
done > ../libadb-api.txt 2>&1
cat proguard.txt >> ../libadb-api.txt 2>/dev/null
cp AndroidManifest.xml ../libadb-manifest.txt
cd .. && rm -rf x libadb.aar
cat libadb.pom | sed -n 1,80p
for f in IBMPlexSansArabic-Regular IBMPlexSansArabic-Medium IBMPlexSansArabic-SemiBold IBMPlexSansArabic-Bold; do
  curl -sSfLo /tmp/$f.ttf https://raw.githubusercontent.com/google/fonts/main/ofl/ibmplexsansarabic/$f.ttf; done
for f in BarlowCondensed-Medium BarlowCondensed-SemiBold; do
  curl -sSfLo /tmp/$f.ttf https://raw.githubusercontent.com/google/fonts/main/ofl/barlowcondensed/$f.ttf; done
ls -la /tmp/*.ttf | tee fonts.txt
