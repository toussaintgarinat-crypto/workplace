import unittest
import alerte

NOW = 2_000_000


def statut(**plus):
    return {'last_attempt_success': True, 'last_transfer_success': True,
            'last_transferred_source_timestamp': NOW - 3600, **plus}


class AlerteTests(unittest.TestCase):
    def test_tout_va_bien_silence(self):
        self.assertIsNone(alerte.message(statut(), 86400, NOW))

    def test_copie_trop_ancienne_meme_si_aucun_essai_n_a_echoue(self):
        texte = alerte.message(statut(last_transferred_source_timestamp=NOW - 3 * 86400), 86400, NOW)
        self.assertIn('3 jour', texte)

    def test_export_ou_copie_en_echec(self):
        self.assertIn('export', alerte.message(statut(last_attempt_success=False), 86400, NOW))
        self.assertIn('copie', alerte.message(statut(last_transfer_success=False), 86400, NOW))

    def test_jamais_copie(self):
        self.assertIn('aucune copie', alerte.message({}, 86400, NOW))


if __name__ == '__main__':
    unittest.main()
