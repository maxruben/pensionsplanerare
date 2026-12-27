"""Tester för plan_analysis.py: brytpunkt och vårdbuffert."""

import unittest
from types import SimpleNamespace

from plan_analysis import (brackets_with_extra, care_buffer, crossovers,
                           first_negative)


def fake_calc(start_year, start_age, values, attr='kvar_1'):
    """Låtsas-beräkning med givna Kvar-värden per år."""
    rows = [SimpleNamespace(year=start_year + k, age=start_age + k, **{attr: v})
            for k, v in enumerate(values)]
    return SimpleNamespace(yearly=rows)


def cost(age, brackets):
    """Samma regel som pension_planner.cost."""
    for limit, c in brackets:
        if age <= limit:
            return c
    return brackets[-1][1] if brackets else 0


class CrossoversTest(unittest.TestCase):
    def test_en_korsning(self):
        a = fake_calc(2030, 66, [100, 200, 300, 250, 150])
        b = fake_calc(2030, 66, [50, 100, 280, 300, 400])
        r = crossovers(a, b, 'kvar_1')
        self.assertEqual(r['first_leader'], 'a')
        self.assertEqual(r['last_leader'], 'b')
        self.assertEqual(r['crossings'], [(2033, 69, 'b')])
        self.assertEqual(r['max_lead_a'], (100, 2031, 67))
        self.assertEqual(r['max_lead_b'], (250, 2034, 70))

    def test_lika_ar_behaller_ledaren(self):
        a = fake_calc(2030, 66, [10, 20, 20, 30])
        b = fake_calc(2030, 66, [5, 20, 20, 25])
        r = crossovers(a, b, 'kvar_1')
        self.assertEqual(r['crossings'], [])
        self.assertEqual(r['last_leader'], 'a')
        self.assertIsNone(r['max_lead_b'])

    def test_bara_gemensamma_ar_jamfors(self):
        a = fake_calc(2030, 66, [10, 20, 30])
        b = fake_calc(2031, 67, [25, 25, 25])
        r = crossovers(a, b, 'kvar_1')
        self.assertEqual(r['first_leader'], 'b')
        self.assertEqual(r['crossings'], [(2032, 68, 'a')])

    def test_identiska_planer(self):
        a = fake_calc(2030, 66, [1, 2, 3])
        r = crossovers(a, a, 'kvar_1')
        self.assertIsNone(r['first_leader'])
        self.assertIsNone(r['last_leader'])


class BracketsWithExtraTest(unittest.TestCase):
    BR = [(63, 24000), (70, 28000), (80, 23000), (100, 21500)]

    def test_kostnad_per_alder(self):
        extra = brackets_with_extra(self.BR, 75, 5000)
        for age in range(55, 110):
            want = cost(age, self.BR) + (5000 if age >= 75 else 0)
            self.assertEqual(cost(age, extra), want, f'ålder {age}')

    def test_start_pa_brytpunktsgrans(self):
        extra = brackets_with_extra(self.BR, 71, 1000)
        for age in range(60, 105):
            want = cost(age, self.BR) + (1000 if age >= 71 else 0)
            self.assertEqual(cost(age, extra), want, f'ålder {age}')

    def test_efter_sista_brytpunkten(self):
        br = [(70, 20000), (85, 18000)]
        extra = brackets_with_extra(br, 90, 3000)
        self.assertEqual(cost(89, extra), 18000)
        self.assertEqual(cost(90, extra), 21000)
        self.assertEqual(cost(100, extra), 21000)

    def test_tomma_brytpunkter(self):
        self.assertEqual(brackets_with_extra([], 80, 0), [])
        self.assertEqual(cost(90, brackets_with_extra([], 80, 500)), 500)


class CareBufferTest(unittest.TestCase):
    """Låtsasmodell: 100 000 kr sparat, inkomst 20 000 kr/mån, 66–95 år."""

    def calc_fn(self, brackets):
        kvar, rows = 100_000, []
        for k, age in enumerate(range(66, 96)):
            kvar += 12 * (20_000 - cost(age, brackets))
            rows.append(SimpleNamespace(year=2030 + k, age=age, kvar_1=kvar))
        return SimpleNamespace(yearly=rows)

    def test_storsta_tillagg(self):
        br = [(100, 20_000)]  # går jämnt ut utan tillägg
        r = care_buffer(self.calc_fn, br, 90, 'kvar_1')
        # 6 år (90–95) med tillägg ska rymmas i 100 000 kr → 1 388 kr/mån
        self.assertEqual(r['extra'], 1300)
        self.assertFalse(r['capped'])
        self.assertIsNone(r['runs_out_at'])
        self.assertEqual(r['kvar_end'], 100_000)
        # Resultatet klarar sig, nästa steg gör det inte
        self.assertIsNone(first_negative(
            self.calc_fn(brackets_with_extra(br, 90, 1300)), 'kvar_1'))
        self.assertIsNotNone(first_negative(
            self.calc_fn(brackets_with_extra(br, 90, 1400)), 'kvar_1'))

    def test_tar_slut_utan_tillagg(self):
        r = care_buffer(self.calc_fn, [(100, 21_000)], 85, 'kvar_1')
        self.assertIsNone(r['extra'])
        self.assertIsNotNone(r['runs_out_at'])

    def test_tak(self):
        r = care_buffer(self.calc_fn, [(100, 0)], 85, 'kvar_1', max_extra=5000)
        self.assertEqual(r['extra'], 5000)
        self.assertTrue(r['capped'])


if __name__ == '__main__':
    unittest.main()
