#!/bin/bash
# The two open typefaces of the app (SIL Open Font License), straight from their public home.
set -e
to=app/src/main/res/font
at=https://raw.githubusercontent.com/google/fonts/main/ofl
mkdir -p $to
get() { [ -s "$to/$2.ttf" ] || curl -sSfL --retry 4 -o "$to/$2.ttf" "$at/$1.ttf"; }
get ibmplexsansarabic/IBMPlexSansArabic-Regular plex_regular
get ibmplexsansarabic/IBMPlexSansArabic-Medium plex_medium
get ibmplexsansarabic/IBMPlexSansArabic-SemiBold plex_semibold
get ibmplexsansarabic/IBMPlexSansArabic-Bold plex_bold
get barlowcondensed/BarlowCondensed-Medium barlow_medium
get barlowcondensed/BarlowCondensed-SemiBold barlow_semibold
# the exact files the app was drawn with
sha256sum -c - <<SUMS
262bd143292ce479ee0cd09a42b47ab173fca8e9c6eb5ed0b5c8a845bc371d17  $to/barlow_medium.ttf
7b619d14bc2327509a9ef32b0890f709626f7ecc9ff61191c2a4314c5499d2d9  $to/barlow_semibold.ttf
691e0c891a38637ae6bbdb69700f8042cb0724a137bee615068ffdb92244f61f  $to/plex_bold.ttf
b8363ab9f733dfa4f8e96b8b2102c24b5cf4110fb96d1d3d9a9412f6fb49cf74  $to/plex_medium.ttf
6f611412270a132bbac838da9259d4c68569b4175f3b3b8fa3fa36a30b56dab9  $to/plex_regular.ttf
597bd5502e5997be4414e4c9c88834b30ff3784250c84f20bce2b20e53ebd467  $to/plex_semibold.ttf
SUMS
