# Calendrier Familial — coque iOS (S250-1)
Coque Capacitor qui charge l'app (`server.url`). Aucun secret ici : l'URL est une configuration.
- Dev : `node proxy-dev.js` (relaie localhost:8400 vers Traefik de la VM 100 avec l'en-tête Host de test), puis `npm i && npx cap sync ios`.
- Build simulateur : `xcodebuild -project ios/App/App.xcodeproj -scheme App -destination 'platform=iOS Simulator,name=iPhone 17' build`.
- HTTP clair toléré (`cleartext`) pour le dev seulement : à retirer avec une URL HTTPS en diffusion. Signature/profils : jamais dans git.

## Android (S250b)
Outils dans `~/.local/android` (JDK 21, SDK 36, émulateur). `./build.sh android` → `android/app/build/outputs/apk/debug/app-debug.apk`. Émulateur : `adb reverse tcp:8400 tcp:8400` puis `node proxy-dev.js`. `./build.sh ios|android` lit `APP_URL` ; `RELEASE=1` exige https. Keystore (`*.jks`) : jamais dans git.
