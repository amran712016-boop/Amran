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
sha256sum $to/*.ttf
