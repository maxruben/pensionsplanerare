"""Tester för archive_version.py: versionsnummer i zip-nedladdning."""

import unittest

import archive_version
from archive_version import version_from_describe


class VersionFromDescribeTest(unittest.TestCase):
    def test_commits_efter_tagg(self):
        self.assertEqual(version_from_describe('v1.12.0-4-gafb9399'), 'v1.16.0')

    def test_exakt_pa_tagg(self):
        self.assertEqual(version_from_describe('v1.12.0'), 'v1.12.0')

    def test_okant_format(self):
        for s in ('', 'afb9399', '1.12.0', '$Format:%(describe)$', None):
            self.assertIsNone(version_from_describe(s), s)

    def test_i_klonat_repo_ar_platshallarna_kvar(self):
        # git fyller bara i platshållarna i zip-arkiv; i repot ska de stå kvar
        if archive_version.ARCHIVE_SHA.startswith('$Format'):
            self.assertIsNone(archive_version.archive_info())


if __name__ == '__main__':
    unittest.main()
