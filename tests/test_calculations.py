"""Tester för beräkningskärnan i pension_planner.py.

SNAPSHOT innehåller slutvärdena (Kvar #1, #2, #3 sista året) för alla
scenarier i test_scenarios.py, räknade med den nuvarande modellen. Testet
fångar oavsiktliga ändringar i beräkningarna. Ändrar du beräkningarna med
flit: kontrollera att de nya värdena är rimliga, uppdatera SNAPSHOT
(skriptet i docstringen för test_snapshot) och beskriv ändringen i
BERAKNINGAR.md.
"""

import unittest

import pension_planner as pp
from fixtures import make_minpension_text
from parsing import parse_minpension_text
from plan_analysis import care_buffer
from test_scenarios import SCENARIOS

# (sista år, kvar_1, kvar_2, kvar_3) för tillväxt 0 %, 2 % månadsvis, 2 % årsvis
SNAPSHOT = {
    'Minimal': [
        (2053, -2577500, -2577500, -2577500),
        (2053, -3243571, -3243571, -3243571),
        (2053, -3207068, -3207068, -3207068),
    ],
    'Tidig pension': [
        (2053, 1760000, -40000, 860000),
        (2053, 2168717, 31135, 1099926),
        (2053, 2162485, 44426, 1103455),
    ],
    'Komplex plan': [
        (2053, 2732500, 600000, 1666250),
        (2053, 4033802, 1041208, 2537505),
        (2053, 4006772, 1041208, 2523990),
    ],
    'Sen pension': [
        (2053, 2806000, 1366000, 2086000),
        (2053, 3952401, 2121578, 3036990),
        (2053, 3936997, 2138278, 3037637),
    ],
    'Underskott': [
        (2053, -1878000, -1878000, -1878000),
        (2053, -2377394, -2377394, -2377394),
        (2053, -2351600, -2351600, -2351600),
    ],
    'Dec-född': [
        (2053, 2400500, 164000, 1282250),
        (2053, 3035031, 307088, 1671060),
        (2053, 3015285, 318455, 1666870),
    ],
    'Statisk': [
        (2050, -272000, -332000, -302000),
        (2050, -362347, -428707, -395527),
        (2050, -352895, -418649, -385772),
    ],
    'Variabel': [
        (2053, 563500, -262500, 150500),
        (2053, 1289785, -1121, 644332),
        (2053, 1287652, 8647, 648149),
    ],
    'Kortfristig': [
        (2053, -1412000, -1412000, -1412000),
        (2053, -1773338, -1773338, -1773338),
        (2053, -1745953, -1745953, -1745953),
    ],
    'Disparit': [
        (2053, -444000, -2220000, -1332000),
        (2053, 272716, -2542924, -1135104),
        (2053, 275020, -2514903, -1119942),
    ],
    '2026-11 10 år': [
        (2053, 1533000, 211000, 872000),
        (2053, 2419763, 421858, 1420810),
        (2053, 2404337, 473591, 1438964),
    ],
    '2026-11 12 år': [
        (2053, 1473000, 277000, 875000),
        (2053, 2272751, 507005, 1389878),
        (2053, 2258665, 577803, 1418234),
    ],
    '2026-11 15 år': [
        (2053, 1383000, 313000, 848000),
        (2053, 2061365, 548066, 1304715),
        (2053, 2049203, 630539, 1339871),
    ],
    'Bred portfölj 14': [
        (2053, 4190500, 800000, 2495250),
        (2053, 6254591, 1388278, 3821434),
        (2053, 6210478, 1388278, 3799378),
    ],
    'Maximal portfölj 18': [
        (2053, 5963500, 1200000, 3581750),
        (2053, 9047948, 2082417, 5565182),
        (2053, 8984734, 2082417, 5533575),
    ],
}

GROWTH_CASES = ((0.0, 'monthly'), (2.0, 'monthly'), (2.0, 'yearly'))


class CalcTestCase(unittest.TestCase):
    def setUp(self):
        self._end_age = pp.END_AGE
        pp.END_AGE = 90

    def tearDown(self):
        pp.END_AGE = self._end_age


class CostTest(unittest.TestCase):
    def test_kostnad_per_alder(self):
        br = [(63, 24000), (70, 28000), (100, 21500)]
        self.assertEqual(pp.cost(60, br), 24000)
        self.assertEqual(pp.cost(63, br), 24000)
        self.assertEqual(pp.cost(64, br), 28000)
        self.assertEqual(pp.cost(100, br), 21500)
        self.assertEqual(pp.cost(105, br), 21500)  # över sista gränsen
        self.assertEqual(pp.cost(70, []), 0)


class SnapshotTest(CalcTestCase):
    def test_snapshot(self):
        """Uppdatera SNAPSHOT (bara vid avsiktlig modelländring):

        python -c "import pension_planner as pp; from test_scenarios import SCENARIOS; pp.END_AGE=90; [print(repr(s['parsed'].plan_name), [(r.year, round(r.kvar_1), round(r.kvar_2), round(r.kvar_3)) for g, m in ((0.0,'monthly'),(2.0,'monthly'),(2.0,'yearly')) for r in [pp.calculate_plan(s['parsed'], s['sparande'], s['brackets'], growth_pct=g, growth_mode=m).yearly[-1]]]) for s in SCENARIOS]"
        """
        self.assertEqual(len(SNAPSHOT), len(SCENARIOS))
        for s in SCENARIOS:
            name = s['parsed'].plan_name
            for (g, mode), want in zip(GROWTH_CASES, SNAPSHOT[name]):
                with self.subTest(plan=name, growth=g, mode=mode):
                    r = pp.calculate_plan(s['parsed'], s['sparande'], s['brackets'],
                                          growth_pct=g, growth_mode=mode).yearly[-1]
                    got = (r.year, round(r.kvar_1), round(r.kvar_2), round(r.kvar_3))
                    self.assertEqual(got, want)


class EgenskaperTest(CalcTestCase):
    def setUp(self):
        super().setUp()
        self.parsed = parse_minpension_text(make_minpension_text())
        self.brackets = [(70, 16000), (100, 15000)]

    def calc(self, **kw):
        return pp.calculate_plan(self.parsed, 300_000, self.brackets, **kw)

    def test_ar_och_alder(self):
        rows = self.calc().yearly
        self.assertEqual(rows[0].year, 2027)
        years = [r.year for r in rows]
        self.assertEqual(years, list(range(years[0], years[0] + len(years))))
        self.assertEqual(rows[0].age, 2027 - 1962)

    def test_kvar_ordning(self):
        """Spara allt överskott ≥ spara hälften ≥ spara inget."""
        for kw in ({}, {'growth_pct': 2.0}, {'growth_pct': 2.0, 'growth_mode': 'yearly'}):
            for r in self.calc(**kw).yearly:
                self.assertGreaterEqual(r.kvar_1 + 1e-6, r.kvar_3, (kw, r.year))
                self.assertGreaterEqual(r.kvar_3 + 1e-6, r.kvar_2, (kw, r.year))

    def test_tillvaxt_okar_kvar(self):
        a = self.calc().yearly[-1]
        b = self.calc(growth_pct=2.0).yearly[-1]
        self.assertGreater(b.kvar_1, a.kvar_1)

    def test_hogre_utgifter_minskar_kvar(self):
        a = self.calc().yearly[-1]
        b = pp.calculate_plan(self.parsed, 300_000, [(70, 17000), (100, 16000)]).yearly[-1]
        self.assertLess(b.kvar_2, a.kvar_2)

    def test_vardbuffert_med_riktig_berakning(self):
        def calc_fn(br):
            return pp.calculate_plan(self.parsed, 300_000, br)
        r = care_buffer(calc_fn, self.brackets, 85, 'kvar_3')
        self.assertIsNotNone(r['extra'])
        self.assertGreater(r['extra'], 0)
        self.assertFalse(r['capped'])


class SerialiseringTest(unittest.TestCase):
    def test_parsed_plan_fram_och_tillbaka(self):
        from fixtures import POLICY_IDS
        p = parse_minpension_text(make_minpension_text(policy_ids=POLICY_IDS))
        back = pp._dict_to_parsed_plan(pp._parsed_plan_to_dict(p))
        self.assertEqual(back.plan_name, p.plan_name)
        self.assertEqual((back.birth_year, back.birth_month), (p.birth_year, p.birth_month))
        self.assertEqual(back.earliest_start, p.earliest_start)
        self.assertEqual(back.insurances, p.insurances)
        self.assertEqual(back.breakpoints, p.breakpoints)


if __name__ == '__main__':
    unittest.main()
