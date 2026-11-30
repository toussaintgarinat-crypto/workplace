# S250-1 — preuve (2026-11-30) : coque iOS dans le simulateur
Capacitor 8.6.3, Xcode 26.3, iPhone 17 (simulateur iOS 26.3.1). L'app Calendrier Familial (VM 100, Traefik, hôte de test) s'affiche dans la coque via `proxy-dev.js` : `simulateur-ios.png`.
- Constat 1 (corrigé) : en-tête sous l'encoche → `ios.contentInset: "always"`.
- Constat 2 (NON résolu) : les emojis des onglets s'affichent en carrés « ? ». Texte accentué correct, donc pas un souci de charset ; piste : police emoji du simulateur x86 — à vérifier sur un autre simulateur / un vrai iPhone avant d'incriminer l'app.
- Bande blanche derrière la barre d'état : fixer `backgroundColor` (non refait).
- Non fait : signature, appareil réel, HTTPS, snippet de signalement dans l'app (S250-2).
