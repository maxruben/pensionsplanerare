"""Analyser som jämför planer: brytpunkt och vårdbuffert.

Ren beräkning utan GUI, så att den kan testas separat. Används av
Jämför planer-fönstrets flik "Brytpunkt & vård".

- Brytpunkt: när en plans Kvar går om en annans. Typiskt har en plan med
  kort uttagstid mer kvar de första decennierna, medan en livsvarig plan
  går om först högt upp i åldrarna.
- Vårdbuffert: hur stor extra månadskostnad (vård, äldreboende, mediciner)
  från en viss ålder en plan klarar utan att Kvar blir negativt före slutet.
"""

KVAR_ATTRS = ('kvar_1', 'kvar_2', 'kvar_3')


# ---- Brytpunkt --------------------------------------------------------------

def crossovers(calc_a, calc_b, kvar_attr: str) -> dict:
    """Jämför två beräknade planer år för år på valt Kvar-mått.

    Returnerar dict med:
      crossings: [(år, ålder, ledare)] — år då ledningen byter plan
                 ('a' eller 'b' leder därefter). Första årets ledning räknas
                 inte som en korsning.
      first_leader / last_leader: 'a', 'b' eller None (lika/okänt)
      max_lead_a / max_lead_b: (belopp, år, ålder) för största ledningen,
                               eller None om planen aldrig leder.
    """
    ya = {r.year: r for r in calc_a.yearly}
    yb = {r.year: r for r in calc_b.yearly}
    years = sorted(set(ya) & set(yb))
    result = {
        'crossings': [], 'first_leader': None, 'last_leader': None,
        'max_lead_a': None, 'max_lead_b': None,
    }
    leader = None
    for y in years:
        diff = getattr(ya[y], kvar_attr) - getattr(yb[y], kvar_attr)
        age = ya[y].age
        if diff > 0:
            cur = 'a'
            if result['max_lead_a'] is None or diff > result['max_lead_a'][0]:
                result['max_lead_a'] = (diff, y, age)
        elif diff < 0:
            cur = 'b'
            if result['max_lead_b'] is None or -diff > result['max_lead_b'][0]:
                result['max_lead_b'] = (-diff, y, age)
        else:
            continue  # lika — behåll tidigare ledare
        if leader is None:
            result['first_leader'] = cur
        elif cur != leader:
            result['crossings'].append((y, age, cur))
        leader = cur
    result['last_leader'] = leader
    return result


# ---- Vårdbuffert ------------------------------------------------------------

def brackets_with_extra(brackets: list, from_age: int, extra: float) -> list:
    """Utgiftsbrytpunkter med `extra` kr/mån tillagt från och med `from_age`.

    brackets = [(gräns_ålder, kostnad), …] stigande, där kostnaden gäller för
    åldrar <= gräns_ålder (se pension_planner.cost). Brytpunkten som
    innehåller from_age delas så att tillägget börjar exakt vid from_age.
    """
    if not brackets:
        return [(999, extra)] if extra else []
    out = []
    prev_limit = None
    for limit, c in brackets:
        if limit < from_age:
            out.append((limit, c))
        else:
            lower = (prev_limit + 1) if prev_limit is not None else -10**6
            if lower < from_age:
                out.append((from_age - 1, c))
            out.append((limit, c + extra))
        prev_limit = limit
    last_limit, last_cost = brackets[-1]
    if last_limit < from_age:
        # Tillägget börjar efter sista brytpunkten — cost() använder sista
        # brytpunktens kostnad för högre åldrar. Låt den gälla fram till
        # from_age och lägg till en egen brytpunkt med tillägget därefter.
        if last_limit < from_age - 1:
            out.append((from_age - 1, last_cost))
        out.append((10**6, last_cost + extra))
    return out


def first_negative(calc, kvar_attr: str):
    """(år, ålder) första året Kvar är negativt, eller None."""
    for r in calc.yearly:
        if getattr(r, kvar_attr) < 0:
            return r.year, r.age
    return None


def care_buffer(calc_fn, brackets: list, from_age: int, kvar_attr: str,
                max_extra: int = 200_000, step: int = 100) -> dict:
    """Största extra kr/mån från `from_age` som planen klarar utan att Kvar
    blir negativt något år.

    calc_fn(brackets) -> CalculatedPlan räknar planen med givna
    utgiftsbrytpunkter (övriga inställningar bundna av anroparen).

    Returnerar dict med:
      extra:        största klarade tillägg (avrundat nedåt till `step`),
                    0 om planen klarar sig utan tillägg men inte med `step`,
                    None om Kvar blir negativt redan utan tillägg.
      capped:       True om planen klarar även max_extra.
      runs_out_at:  (år, ålder) då Kvar blir negativt utan tillägg, annars None.
      kvar_end:     Kvar sista året utan tillägg.
    """
    base = calc_fn(brackets)
    res = {
        'extra': None, 'capped': False,
        'runs_out_at': first_negative(base, kvar_attr),
        'kvar_end': getattr(base.yearly[-1], kvar_attr) if base.yearly else None,
    }
    if res['runs_out_at'] is not None:
        return res

    def ok(extra):
        calc = calc_fn(brackets_with_extra(brackets, from_age, extra))
        return first_negative(calc, kvar_attr) is None

    if ok(max_extra):
        res['extra'] = max_extra
        res['capped'] = True
        return res
    lo, hi = 0, max_extra // step  # i enheter av step; ok(lo) sant, ok(hi) falskt
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if ok(mid * step):
            lo = mid
        else:
            hi = mid
    res['extra'] = lo * step
    return res
