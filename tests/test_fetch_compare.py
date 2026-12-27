"""Tester för fetch_compare.py: komplett hämtning och jämförelse av hämtningar."""

import unittest

from fetch_compare import compare_fetches, fetch_problems
from fixtures import POLICY_IDS, categories, column_totals, make_minpension_text
from parsing import parse_minpension_text


def parse(**kw):
    return parse_minpension_text(make_minpension_text(**kw))


class FetchProblemsTest(unittest.TestCase):
    def test_komplett_hamtning(self):
        self.assertEqual(fetch_problems(parse()), [])
        self.assertEqual(fetch_problems(parse(policy_ids=POLICY_IDS)), [])

    def test_kategori_inte_utfalld(self):
        problems = fetch_problems(parse(collapsed=('Allmän pension',)))
        self.assertEqual(len(problems), 2)
        self.assertIn('Inkomstpension', problems[0])
        self.assertIn('Premiepension', problems[0])
        self.assertIn('2 av 4 perioder', problems[1])
        self.assertIn('17 500 kr saknas', problems[1])

    def test_summa_stammer_inte(self):
        totals = column_totals()
        totals[3] += 500
        problems = fetch_problems(parse(before_tax=totals))
        self.assertEqual(len(problems), 1)
        self.assertIn('2032-01: 500 kr saknas', problems[0])

    def test_avrundning_tolereras(self):
        totals = column_totals()
        totals[2] += 3  # under 1 kr per försäkring
        self.assertEqual(fetch_problems(parse(before_tax=totals)), [])

    def test_manuell_text_utan_belopp_per_forsakring(self):
        # Alla kategorier hopfällda = som manuellt inklistrad text
        cats = ('Privat pension', 'Tjänstepension', 'Allmän pension')
        self.assertEqual(fetch_problems(parse(collapsed=cats)), [])

    def test_inga_belopp_alls(self):
        self.assertTrue(fetch_problems(parse_minpension_text('Planera uttag')))
        self.assertTrue(fetch_problems(None))


class CompareFetchesTest(unittest.TestCase):
    def test_identiska_hamtningar(self):
        a = parse(policy_ids=POLICY_IDS)
        b = parse(policy_ids=POLICY_IDS)
        self.assertEqual(compare_fetches(a, b), [])

    def _swapped(self):
        """ITPK-försäkringarna har bytt plats på minpension.se."""
        cats = categories()
        tp = cats[1][1]
        tp[1], tp[2] = tp[2], tp[1]
        ids = list(POLICY_IDS)
        ids[2], ids[3] = ids[3], ids[2]
        return cats, ids

    def test_bytt_plats_med_nummer(self):
        cats, ids = self._swapped()
        msgs = compare_fetches(parse(policy_ids=POLICY_IDS),
                               parse(cats=cats, policy_ids=ids))
        self.assertEqual(len(msgs), 2)
        self.assertTrue(all('har bytt plats' in m for m in msgs))
        # Beloppen följer försäkringen — inga falska beloppsändringar
        self.assertFalse(any('belopp' in m for m in msgs))
        # Bara kort nummer visas
        self.assertFalse(any(pid in m for m in msgs for pid in POLICY_IDS))

    def test_bytt_plats_utan_gamla_nummer(self):
        cats, ids = self._swapped()
        msgs = compare_fetches(parse(), parse(cats=cats, policy_ids=ids))
        self.assertTrue(any('#1' in m and 'belopp' in m for m in msgs))
        self.assertIn('saknar försäkringsnummer', msgs[-1])

    def test_belopp_och_uttag_andrat(self):
        cats = categories()
        name, start, _, amounts = cats[1][1][0]
        cats[1][1][0] = (name, start, '10 år', [a * 2 for a in amounts])
        msgs = compare_fetches(parse(policy_ids=POLICY_IDS),
                               parse(cats=cats, policy_ids=POLICY_IDS))
        self.assertEqual(len(msgs), 1)
        self.assertIn('uttag ändrat 2027-01, livet ut → 2027-01, 10 år', msgs[0])
        self.assertIn('6 500 → 13 000', msgs[0])

    def test_liten_beloppsandring_ignoreras(self):
        cats = categories()
        name, start, dur, amounts = cats[1][1][0]
        cats[1][1][0] = (name, start, dur, [round(a * 1.05) for a in amounts])
        self.assertEqual(compare_fetches(parse(policy_ids=POLICY_IDS),
                                         parse(cats=cats, policy_ids=POLICY_IDS)), [])

    def test_ny_och_borttagen_forsakring(self):
        cats = categories()
        del cats[0]  # privat pension borta
        tjanste = dict(cats)['Tjänstepension']
        tjanste.append(('Nybolaget - Pension', '2028, januari', '3 år', [0, 0, 900, 0]))
        new_ids = POLICY_IDS[1:4] + ['TEST-0000-9009'] + POLICY_IDS[4:]
        msgs = compare_fetches(parse(policy_ids=POLICY_IDS),
                               parse(cats=cats, policy_ids=new_ids))
        self.assertTrue(any('Nybolaget' in m and 'ny försäkring' in m for m in msgs))
        self.assertTrue(any('Exempelbolaget' in m and 'finns inte längre' in m for m in msgs))


if __name__ == '__main__':
    unittest.main()
