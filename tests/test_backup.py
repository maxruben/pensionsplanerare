"""Tester för backup.py: säkerhetskopior och säker skrivning."""

import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

import backup


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='pp_backup_test_')
        self.path = os.path.join(self.dir, 'mina_planer.json')
        self.t0 = datetime(2026, 12, 27, 15, 0, 0)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, data):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump(data, f)

    def read(self, path=None):
        with open(path or self.path, encoding='utf-8') as f:
            return json.load(f)

    def test_ingen_kopia_av_ny_fil(self):
        self.assertIsNone(backup.make_backup(self.path))
        self.assertFalse(os.path.exists(backup.backup_dir_for(self.path)))

    def test_kopia_av_forra_versionen(self):
        self.write({'v': 1})
        b = backup.make_backup(self.path, now=self.t0)
        self.assertEqual(os.path.basename(b), 'mina_planer_2026-12-27_150000.json')
        self.assertEqual(os.path.basename(os.path.dirname(b)), backup.BACKUP_DIR_NAME)
        self.assertEqual(self.read(b), {'v': 1})

    def test_oforandrad_fil_ger_ingen_ny_kopia(self):
        self.write({'v': 1})
        backup.make_backup(self.path, now=self.t0)
        self.assertIsNone(backup.make_backup(self.path, now=self.t0 + timedelta(minutes=1)))
        self.assertEqual(len(backup.list_backups(self.path)), 1)

    def test_samma_sekund(self):
        self.write({'v': 1})
        backup.make_backup(self.path, now=self.t0)
        self.write({'v': 2})
        b2 = backup.make_backup(self.path, now=self.t0)
        self.assertTrue(b2.endswith('_150000-2.json'))
        self.assertEqual(len(backup.list_backups(self.path)), 2)

    def test_bara_de_senaste_sparas(self):
        for k in range(8):
            self.write({'v': k})
            backup.make_backup(self.path, keep=5, now=self.t0 + timedelta(minutes=k))
        kopior = backup.list_backups(self.path)
        self.assertEqual(len(kopior), 5)
        # Nyast först, och de äldsta är borta
        self.assertEqual(self.read(kopior[0][1]), {'v': 7})
        self.assertEqual(self.read(kopior[-1][1]), {'v': 3})

    def test_andra_filers_kopior_paverkas_inte(self):
        other = os.path.join(self.dir, 'mina_planer_extra.json')
        with open(other, 'w', encoding='utf-8') as f:
            f.write('{}')
        backup.make_backup(other, now=self.t0)
        self.write({'v': 1})
        backup.make_backup(self.path, keep=1, now=self.t0)
        self.assertEqual(len(backup.list_backups(other)), 1)
        self.assertEqual(len(backup.list_backups(self.path)), 1)

    def test_original_och_tid_for_kopia(self):
        self.write({'v': 1})
        b = backup.make_backup(self.path, now=self.t0)
        self.assertEqual(os.path.normcase(backup.original_for_backup(b)),
                         os.path.normcase(os.path.abspath(self.path)))
        self.assertEqual(backup.backup_time(b), self.t0)
        self.assertIsNone(backup.original_for_backup(self.path))

    def test_save_with_backup(self):
        backup.save_with_backup(self.path, {'v': 1})  # ny fil — ingen kopia
        self.assertEqual(backup.list_backups(self.path), [])
        b = backup.save_with_backup(self.path, {'v': 2})
        self.assertEqual(self.read(), {'v': 2})
        self.assertEqual(self.read(b), {'v': 1})
        self.assertFalse(os.path.exists(self.path + '.tmp'))

    def test_misslyckad_skrivning_lamnar_gamla_filen_orord(self):
        self.write({'v': 1})

        class Ej:  # går inte att göra JSON av → fel mitt i skrivningen
            pass
        with self.assertRaises(TypeError):
            backup.atomic_write_json(self.path, {'v': Ej()})
        self.assertEqual(self.read(), {'v': 1})
        self.assertFalse(os.path.exists(self.path + '.tmp'))

    def test_misslyckad_kopia_hindrar_inte_sparande(self):
        self.write({'v': 1})
        with mock.patch.object(backup, 'make_backup', side_effect=OSError('disk')):
            self.assertIsNone(backup.save_with_backup(self.path, {'v': 2}))
        self.assertEqual(self.read(), {'v': 2})


if __name__ == '__main__':
    unittest.main()
