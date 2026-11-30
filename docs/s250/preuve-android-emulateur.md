# S250b — preuve (2026-11-30) : coque Android dans l'émulateur
Outils installés SANS sudo dans `~/.local/android` : JDK Temurin 21, SDK Android 36 (build-tools 36.0.0, platform-tools), émulateur + image `android-35;google_apis;x86_64` (AVD `s250`). `brew install openjdk@21` a échoué (compilation d'une dépendance : python3 sans setuptools) : binaire Adoptium utilisé à la place.
- `./build.sh android` → `app-debug.apk` (Gradle 1 min 30). Installé dans l'émulateur, il charge Calendrier Familial via `adb reverse tcp:8400 tcp:8400` + `proxy-dev.js` : `emulateur-android.png`.
- `10.0.2.2:8400` ne fonctionnait pas (ERR_ADDRESS_UNREACHABLE) : `adb reverse` retenu (le proxy reste en 127.0.0.1, pas exposé au LAN).
- Les emojis des onglets s'affichent correctement sur Android : le « ? » vu sur le simulateur iOS vient donc très probablement de la police emoji du simulateur, pas de l'app (non confirmé sur iOS).
- URL = configuration (`APP_URL`, `capacitor.config.js`) ; `RELEASE=1` refuse une URL non https (testé).
- Non fait : APK signé (keystore), appareil réel, HTTPS, Play Store (reste manuel).
