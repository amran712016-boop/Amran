#!/bin/sh
# Builds libcore.so for Android:  ANDROID_HOME=<sdk> core/build.sh <output folder> <abi>...
# Needs Go 1.26 or newer and the NDK (any version in $ANDROID_HOME/ndk; the newest one is used).
set -eu
out=$1; shift
cd "$(dirname "$0")"
ndk=${ANDROID_NDK_HOME:-$(ls -d "$ANDROID_HOME"/ndk/* | sort -V | tail -1)}
bin=$(ls -d "$ndk"/toolchains/llvm/prebuilt/*/bin)

# Since 1.26 Go's runtime reads the processor's timer while it waits for a lock on 64-bit ARM. Not every system lets an app
# do that: the process is ended then ("illegal instruction"). Here it waits as it did before, without looking at the timer.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
asm=$(go env GOROOT)/src/runtime/asm_arm64.s
awk '
    /^TEXT runtime·procyieldAsm\(SB\)/ {
        print
        print "\tMOVWU\tcycles+0(FP), R0\n\tCBZ\tR0, done\nagain:\n\tYIELD\n\tSUBW\t$1, R0\n\tCBNZ\tR0, again\ndone:\n\tRET"
        inside = 1
        next
    }
    !inside
    inside && /^\tRET/ { inside = 0 }
' "$asm" > "$tmp/asm_arm64.s"
if grep -q '^[^/]*CNT[A-Z]*_EL0' "$tmp/asm_arm64.s"; then echo "core/build.sh: Go still reads the timer in $asm" >&2; exit 1; fi
printf '{"Replace": {"%s": "%s"}}' "$asm" "$tmp/asm_arm64.s" > "$tmp/overlay.json"

for abi; do
    case $abi in
        arm64-v8a) arch=arm64; cc=aarch64-linux-android28-clang ;;
        armeabi-v7a) arch=arm; cc=armv7a-linux-androideabi28-clang ;;
        x86_64) arch=amd64; cc=x86_64-linux-android28-clang ;;
        *) echo "unknown abi: $abi" >&2; exit 1 ;;
    esac
    mkdir -p "$out/$abi"
    # (16 KB pages: phones with Android 15 and newer may refuse a library that is not aligned to them)
    CGO_ENABLED=1 GOOS=android GOARCH=$arch GOARM=7 CC="$bin/$cc" go build -buildmode=c-shared -trimpath -overlay "$tmp/overlay.json" \
        -ldflags "-s -w -buildid= -checklinkname=0 -extldflags '-Wl,-z,max-page-size=16384 -Wl,-soname,libcore.so'" \
        -o "$out/$abi/libcore.so" .
    rm -f "$out/$abi/libcore.h"
done
