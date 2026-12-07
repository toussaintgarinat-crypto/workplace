#!/usr/bin/env bash
# Pilotage d'une instance restaurant autonome. Usage : ./instance.sh <commande>
set -euo pipefail
cd "$(dirname "$0")"
# --env-file : INSTANCE, HOST_PORT, BIND, DOMAINE sont lus dans instance.env (compose ne le fait pas seul).
DC="docker compose"
if [ -f instance.env ]; then
  DC="docker compose --env-file instance.env"
  if grep -q '^DOMAINE=.' instance.env; then DC="$DC --profile https"; fi
fi

cmd="${1:-aide}"; shift || true
case "$cmd" in
  init)   # ./instance.sh init <url-publique>   (ex. http://192.168.1.89:6011 ou https://commande.exemple.fr)
    if [ -f instance.env ]; then echo "instance.env existe déjà — rien écrasé."; exit 1; fi
    url="${1:?donner URL publique, ex. http://192.168.1.89:6011}"
    secret="$(openssl rand -hex 32)"
    sed -e "s|__A_GENERER__|$secret|" -e "s|^RESTAURANT_PUBLIC_URL=.*|RESTAURANT_PUBLIC_URL=$url|" \
        -e "s|^CORS_ORIGINS=.*|CORS_ORIGINS=$url|" instance.env.example > instance.env
    chmod 600 instance.env; mkdir -p data sauvegardes
    echo "instance.env créé (secret généré). Étape suivante : ./instance.sh up" ;;
  up)     mkdir -p data sauvegardes; $DC up -d --build
          sleep 5; ./instance.sh etat ;;
  etat)   port="$(grep '^HOST_PORT=' instance.env | cut -d= -f2)"
          curl -fsS "http://127.0.0.1:${port:-6011}/sante"; echo ;;
  logs)   $DC logs --tail 80 -f restaurant ;;
  stop)   $DC down ;;
  sauvegarder)   # copie COHÉRENTE de la base (API sqlite backup), même en service
    mkdir -p sauvegardes; f="sauvegardes/restaurant-$(date +%Y%m%d-%H%M%S).db"
    $DC exec -T restaurant python -c "import sqlite3;s=sqlite3.connect('/data/restaurant.db');d=sqlite3.connect('/data/.sauv.tmp');s.backup(d);d.close()"
    cp data/.sauv.tmp "$f"; rm -f data/.sauv.tmp; chmod 600 "$f"; echo "Sauvegarde : deploy/$f" ;;
  exporter)      # paquet de déménagement = base + config/secrets (SENSIBLE : transfert en scp/ssh)
    ./instance.sh sauvegarder >/dev/null
    base="$(ls -t sauvegardes/restaurant-*.db | head -1)"
    out="export-$(date +%Y%m%d-%H%M%S).tar.gz"
    tar -czf "$out" --transform "s|^$base\$|data/restaurant.db|" "$base" instance.env
    chmod 600 "$out"; echo "Paquet : deploy/$out — contient les secrets, ne le laissez pas traîner." ;;
  importer)      # ./instance.sh importer export-XXXX.tar.gz   (sur le NOUVEAU serveur, dossier vierge)
    f="${1:?donner le fichier export-*.tar.gz}"
    if [ -f data/restaurant.db ]; then echo "data/restaurant.db existe : refus d'écraser."; exit 1; fi
    tar -xzf "$f"; chmod 600 instance.env; mkdir -p sauvegardes
    echo "Importé. Éditez instance.env (RESTAURANT_PUBLIC_URL, CORS_ORIGINS, DOMAINE, BIND) puis ./instance.sh up" ;;
  *) echo "Commandes : init <url> | up | etat | logs | stop | sauvegarder | exporter | importer <fichier>" ;;
esac
