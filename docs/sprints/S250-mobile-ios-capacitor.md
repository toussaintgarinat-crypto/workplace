# S250 — Mobile : iOS d'abord (Capacitor), Android ensuite

Épopée : [livraison + support](EPOPEE-livraison-support-assistant.md). Détaché de S249 (décision 2026-11-27). Démarré 2026-11-30.
Dépend de : S246 (Dokploy/Forgejo), S249 (signalement/support). App témoin : **Calendrier Familial** (FastAPI + pages serveur + PWA, sans front JS à compiler).

## Constats de départ (2026-11-30)
- Le Mac a Xcode 26.3 et des simulateurs iPhone ; ni Java, ni Android SDK. La VM 100 n'a pas de runner Forgejo.
- Calendrier Familial est rendu côté serveur : pas de bundle web. Le plus simple est une **coque Capacitor** qui charge l'URL de l'app (`server.url`) : toute mise à jour du serveur est visible sans repasser par l'App Store (= « OTA » de fait).

## Décisions
1. **iOS d'abord, Android = S250b** (runner dédié, hors VM 103).
2. La coque vit dans Workplace : `mobile/calendrier-familial/` (hors dépôt public : URL, identifiants de signature et profils sont personnels).
3. **URL du serveur = configuration** (`APP_URL` à la génération), jamais codée en dur ; HTTPS exigé pour une vraie diffusion, HTTP local toléré en simulateur (exception ATS explicite, retirée en release).
4. Signature, certificats et profils = secrets (jamais dans git) ; publication App Store reste manuelle.
5. Le Mac est le runner iOS (joignable par le mesh NetBird) ; l'assistant ne déclenche un build que via l'approbation S245 (niveau reversible).

## Tranches
- **S250-1 (fait, preuve simulateur : `docs/s250/preuve-ios-simulateur.md`)** : coque Capacitor iOS qui compile et se lance dans le simulateur, chargeant l'app.
- **S250-2** : script de build reproductible (`outils/build_ios.sh`) + garde de secrets ; intégration du snippet `signaler.js` (S249b) dans la coque.
- **S250-3** : runner Forgejo sur le Mac (macOS) et capacité `livraison_mobile_construire` soumise à approbation.
- **S250b (fait, preuve émulateur : `docs/s250/preuve-android-emulateur.md`)** : Android (JDK 21, SDK 36, Gradle) ; `mobile/calendrier-familial/build.sh android|ios`. Reste : keystore + APK signé, runner (S250-3).

## Hors périmètre
Publication stores, notifications push, accès natif (caméra, fichiers) : à ouvrir si un besoin réel apparaît.
