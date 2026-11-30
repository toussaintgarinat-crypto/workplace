#!/usr/bin/env bash
# Usage : ./build.sh android|ios   (APP_URL=https://… pour une vraie cible ; défaut = proxy de dev)
set -euo pipefail
cd "$(dirname "$0")"
export JAVA_HOME="${JAVA_HOME:-$HOME/.local/android/jdk/Contents/Home}"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/.local/android/sdk}"
# Garde : une cible de diffusion exige une URL https explicite (jamais HTTP clair / hôte local)
if [ "${RELEASE:-0}" = "1" ]; then case "${APP_URL:-}" in https://*) ;; *) echo "RELEASE=1 exige APP_URL en https" >&2; exit 1;; esac; fi
case "${1:-}" in
  android)
    export APP_URL="${APP_URL:-http://localhost:5100/dashboard}"   # l'émulateur atteint le proxy du Mac via `adb reverse tcp:5100 tcp:5100`
    echo "sdk.dir=$ANDROID_HOME" > android/local.properties
    npx cap sync android
    (cd android && ./gradlew assembleDebug)
    echo "APK : android/app/build/outputs/apk/debug/app-debug.apk" ;;
  ios)
    export APP_URL="${APP_URL:-http://localhost:5100/dashboard}"
    npx cap sync ios
    xcodebuild -project ios/App/App.xcodeproj -scheme App -configuration Debug \
      -destination 'platform=iOS Simulator,name=iPhone 17' -derivedDataPath build/ios build ;;
  *) echo "usage: $0 android|ios" >&2; exit 2 ;;
esac
