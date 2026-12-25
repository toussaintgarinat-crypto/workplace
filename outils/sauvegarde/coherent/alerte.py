"""Prévient sur Telegram quand la sauvegarde n'est plus à jour. À lancer par cron, hors du job."""
import argparse
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path


def message(status, rpo_seconds, now):
    copie = status.get('last_transferred_source_timestamp') or status.get('last_transfer_timestamp') or 0
    problemes = []
    if status.get('last_attempt_success') is False:
        problemes.append('le dernier export a échoué')
    if status.get('last_transfer_success') is False:
        problemes.append('la dernière copie a échoué')
    if not copie:
        problemes.append('aucune copie indépendante n’a jamais réussi')
    elif now - copie > rpo_seconds:
        jours = max(1, int((now - copie) // 86400))
        problemes.append(f'la dernière copie date de {jours} jour(s)')
    return 'Sauvegarde du HP : ' + ', '.join(problemes) + '.' if problemes else None


def lire_env(path):
    valeurs = {}
    if path.is_file():
        for ligne in path.read_text().splitlines():
            if '=' in ligne and not ligne.lstrip().startswith('#'):
                cle, valeur = ligne.split('=', 1)
                valeurs[cle.strip()] = valeur.strip().strip('"\'')
    return valeurs


def envoyer(texte, depot):
    local = lire_env(depot / 'outils/observabilite/.env')
    jeton = local.get('TELEGRAM_BOT_TOKEN') or lire_env(depot / '.env')['TELEGRAM_BOT_TOKEN']
    corps = {'chat_id': local['TELEGRAM_CHAT_ID'], 'text': texte}
    if local.get('TELEGRAM_TOPIC_ID'):
        corps['message_thread_id'] = local['TELEGRAM_TOPIC_ID']
    try:
        urllib.request.urlopen(f'https://api.telegram.org/bot{jeton}/sendMessage',
                               urllib.parse.urlencode(corps).encode(), timeout=30).close()
    except OSError:
        raise SystemExit('Envoi Telegram impossible') from None  # sans l'adresse, qui porte le jeton


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path('/home/debian/.local/share/workplace-backups'))
    p.add_argument('--depot', type=Path, default=Path('/home/debian/workplace'))
    p.add_argument('--essai', action='store_true', help='envoie un message de test')
    a = p.parse_args()
    rpo = json.loads(Path(__file__).with_name('inventory-hp.json').read_text())['rpo_seconds']
    try:
        status = json.loads((a.root / 'status.json').read_text())
    except (OSError, ValueError):
        status = {}
    texte = message(status, rpo, time.time())
    if a.essai:
        texte = 'Essai de l’alerte de sauvegarde du HP. ' + (texte or 'Tout est à jour.')
    if texte:
        envoyer(texte, a.depot)


if __name__ == '__main__':
    main()
