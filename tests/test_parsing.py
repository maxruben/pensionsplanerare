"""Tester för parsing.py: tolkning av text från minpension.se."""

import unittest

from fixtures import (BIRTH, POLICY_IDS, PLAN_NAME, categories,
                      make_minpension_text)
from parsing import (display_name, extract_age_info, format_policy_block,
                     parse_amount, parse_date, parse_duration,
                     parse_minpension_text, policy_short, split_policy_block)


class HjalpfunktionerTest(unittest.TestCase):
    def test_parse_amount(self):
        self.assertEqual(parse_amount('56 900'), 56900)
        self.assertEqual(parse_amount('12\xa0345'), 12345)
        self.assertEqual(parse_amount('0'), 0)
        self.assertIsNone(parse_amount('-'))
        self.assertIsNone(parse_amount(''))

    def test_parse_date(self):
        self.assertEqual(parse_date('2026, mars'), (2026, 3))
        self.assertEqual(parse_date('2030, December'), (2030, 12))
        self.assertIsNone(parse_date('2026, foo'))
        self.assertIsNone(parse_date('Livet ut'))

    def test_parse_duration(self):
        self.assertEqual(parse_duration('5 år'), (5, 0))
        self.assertEqual(parse_duration('2 år 6 mån'), (2, 6))
        self.assertIsNone(parse_duration('Livet ut'))

    def test_extract_age_info(self):
        self.assertEqual(extract_age_info('64 år, 10 mån', '2027, januari'), (1962, 3))
        self.assertEqual(extract_age_info('65 år', '2027, december'), (1962, 12))
        self.assertEqual(extract_age_info('Från 64 år', '2027, januari'), (None, None))


class ParseMinpensionTextTest(unittest.TestCase):
    def setUp(self):
        self.p = parse_minpension_text(make_minpension_text())

    def test_tom_text(self):
        p = parse_minpension_text('')
        self.assertEqual(p.insurances, [])
        self.assertEqual(p.breakpoints, [])

    def test_plannamn_och_fodelse(self):
        self.assertEqual(self.p.plan_name, PLAN_NAME)
        self.assertEqual((self.p.birth_year, self.p.birth_month), BIRTH)
        self.assertEqual(self.p.earliest_start, (2027, 1))

    def test_forsakringar(self):
        names = [i.name for i in self.p.insurances]
        self.assertEqual(names, [
            'Exempelbolaget - Pensionsförsäkring',
            'Testpension - ITP2 Ålderspension',
            'Testpension - ITPK #1',  # samma namn → #-suffix i visningsordning
            'Testpension - ITPK #2',
            'Inkomstpension',
            'Premiepension',
        ])
        by_name = {i.name: i for i in self.p.insurances}
        self.assertEqual(by_name['Testpension - ITPK #1'].start, (2027, 1))
        self.assertEqual(by_name['Testpension - ITPK #1'].duration, (5, 0))
        self.assertIsNone(by_name['Testpension - ITPK #2'].duration)  # livet ut
        self.assertEqual(by_name['Inkomstpension'].start, (2027, 5))

    def test_brytpunkter(self):
        bps = [(b.date, b.before_tax, b.after_tax) for b in self.p.breakpoints]
        self.assertEqual(bps, [
            ((2026, 6), 40000, 30000),
            ((2027, 1), 10500, 7875),
            ((2027, 5), 28000, 21000),
            ((2032, 1), 24800, 18600),
        ])

    def test_belopp_per_forsakring(self):
        amounts = [i.amounts_before_tax for i in self.p.insurances]
        expected = [a for _, items in categories() for *_, a in items]
        self.assertEqual(amounts, expected)

    def test_kategorisummor(self):
        self.assertEqual(self.p.category_totals['lön'], [40000, 0, 0, 0])
        self.assertEqual(self.p.category_totals['allmän pension'], [0, 0, 17500, 17500])

    def test_hopfalld_kategori_ger_tomma_belopp(self):
        p = parse_minpension_text(make_minpension_text(collapsed=('Allmän pension',)))
        by_name = {i.name: i for i in p.insurances}
        self.assertEqual(by_name['Inkomstpension'].amounts_before_tax, [])
        self.assertEqual(by_name['Testpension - ITPK #2'].amounts_before_tax, [0, 800, 800, 800])

    def test_utan_nummer_ar_policy_id_tomt(self):
        self.assertTrue(all(i.policy_id == '' for i in self.p.insurances))


class ForsakringsnummerTest(unittest.TestCase):
    def test_block_fram_och_tillbaka(self):
        pairs = [('AMF - ITPK', 'TEST-1'), ('Exempel  Liv', 'TEST-2')]
        text = 'sidtext' + format_policy_block(pairs)
        rest, back = split_policy_block(text)
        self.assertEqual(rest.strip(), 'sidtext')
        self.assertEqual(back, [('AMF - ITPK', 'TEST-1'), ('Exempel Liv', 'TEST-2')])

    def test_text_utan_block(self):
        self.assertEqual(split_policy_block('bara text'), ('bara text', []))

    def test_nummer_kopplas_i_visningsordning(self):
        p = parse_minpension_text(make_minpension_text(policy_ids=POLICY_IDS))
        self.assertEqual([i.policy_id for i in p.insurances], POLICY_IDS)
        # Blocket påverkar inte resten av tolkningen
        self.assertEqual(len(p.breakpoints), 4)
        self.assertEqual(p.insurances[0].amounts_before_tax, [0, 2000, 2000, 0])

    def test_kort_visning(self):
        self.assertEqual(policy_short('TEST-0000-3003'), '…3003')
        self.assertEqual(policy_short(''), '')
        p = parse_minpension_text(make_minpension_text(policy_ids=POLICY_IDS))
        self.assertEqual(display_name(p.insurances[2]), 'Testpension - ITPK #1 (…3003)')

    def test_hela_numret_visas_aldrig(self):
        p = parse_minpension_text(make_minpension_text(policy_ids=POLICY_IDS))
        for ins in p.insurances:
            self.assertNotIn(ins.policy_id, display_name(ins))


if __name__ == '__main__':
    unittest.main()
