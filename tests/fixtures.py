"""Påhittad testdata: text i samma format som minpension.se ger vid hämtning.

Strukturen (rubriker, tabbar, radordning, kategorier med "(N)", tusentals-
avgränsare med hårt mellanslag) följer en riktig hämtning, men alla namn,
belopp och försäkringsnummer är påhittade. Lägg aldrig in riktiga
pensionsdata eller försäkringsnummer här — repot är publikt.

make_minpension_text() bygger texten från en specifikation så att testerna
kan variera den: byta ordning på försäkringar, ändra belopp, simulera en
kategori som inte fälldes ut vid hämtningen, eller lägga till
försäkringsnummer-blocket som wizarden skriver sist.
"""

import copy

# (datum-text, ålders-text) per brytpunkt. Födelse: mars 1962.
COLUMNS = [
    ('2026, juni', 'Från 64 år, 3 mån'),
    ('2027, januari', '64 år, 10 mån'),
    ('2027, maj', '65 år, 2 mån'),
    ('2032, januari', '69 år, 10 mån - Livet ut'),
]
BIRTH = (1962, 3)

SALARY = [40_000, 0, 0, 0]

# (kategori, [(namn, uttagsstart, uttagslängd, belopp per brytpunkt), …])
CATEGORIES = [
    ('Privat pension', [
        ('Exempelbolaget - Pensionsförsäkring', '2027, januari', '5 år',
         [0, 2_000, 2_000, 0]),
    ]),
    ('Tjänstepension', [
        ('Testpension - ITP2 Ålderspension', '2027, januari', 'Livet ut',
         [0, 6_500, 6_500, 6_500]),
        ('Testpension - ITPK', '2027, januari', '5 år',
         [0, 1_200, 1_200, 0]),
        ('Testpension - ITPK', '2027, januari', 'Livet ut',
         [0, 800, 800, 800]),
    ]),
    ('Allmän pension', [
        ('Inkomstpension', '2027, maj', 'Livet ut', [0, 0, 15_000, 15_000]),
        ('Premiepension', '2027, maj', 'Livet ut', [0, 0, 2_500, 2_500]),
    ]),
]

# Påhittade försäkringsnummer i visningsordning (samma ordning som ovan).
POLICY_IDS = ['TEST-0000-1001', 'TEST-0000-2002', 'TEST-0000-3003',
              'TEST-0000-4004', 'TEST-0000-5005', 'TEST-0000-6006']

PLAN_NAME = '2027-01 Testplan'


def categories():
    """Djup kopia av standardspecifikationen, för tester som ändrar den."""
    return copy.deepcopy(CATEGORIES)


def _kr(v: int) -> str:
    return f'{v:,}'.replace(',', '\xa0')


def column_totals(cats=None, salary=None):
    """Summa före skatt per brytpunkt (lön + alla försäkringar)."""
    cats = CATEGORIES if cats is None else cats
    salary = SALARY if salary is None else salary
    totals = list(salary)
    for _, items in cats:
        for *_, amounts in items:
            totals = [t + a for t, a in zip(totals, amounts)]
    return totals


def make_minpension_text(cats=None, salary=None, collapsed=(), policy_ids=None,
                         plan_name=PLAN_NAME, before_tax=None) -> str:
    """Bygg sidtext som från minpension.se.

    collapsed:  kategorinamn vars försäkringsrader saknas i beloppstabellen
                (kategorin "fälldes inte ut" vid hämtningen).
    policy_ids: lista med nummer i visningsordning → försäkringsnummer-block
                sist i texten (som wizarden skriver). None = inget block.
    before_tax: ersätt "Summa före skatt" (annars rätt summa).
    """
    from parsing import format_policy_block

    cats = CATEGORIES if cats is None else cats
    salary = SALARY if salary is None else salary
    totals = column_totals(cats, salary) if before_tax is None else before_tax

    L = ['', 'Översikt', 'Planera', '', 'Planera uttag', '', 'Dina planer', '',
         plan_name, '', '1', '',
         'Skapad 3 januari 2026, senast ändrad idag 10:15', '',
         'Avbryt', '', 'Spara', '',
         'Uttagsstart för alla pensioner', 'År', '', 'Månad', '',
         'Visa detaljer och ändra per pension',
         'Pensionsförsäkring\tInformation\tUttagsstart\tUttagslängd\t']
    for cat, items in cats:
        if cat == 'Allmän pension':
            L += ['Allmän pension\t', 'Ändra']
            L += [f'{n}\t\t{start}\t{dur}\t' for n, start, dur, _ in items]
        else:
            for n, start, dur, _ in items:
                L += [f'{n}\t\t{start}\t{dur}\t', 'Ändra']
    L += ['Alla belopp är prognoser och visar belopp före skatt.', '',
          'Diagram', 'Tabell', '', 'Lön', 'Framtida privat pension',
          'Framtida tjänstepension', 'Framtida allmän pension',
          'Alla belopp visas som kr/mån']
    for date_text, age_text in COLUMNS:
        L += [age_text, date_text]
    L += ['', 'Summa före skatt'] + [_kr(t) for t in totals]
    L += ['Summa efter skatt (Exempelstad kommun)']
    L += [_kr(round(t * 0.75)) for t in totals]
    L += ['', 'Läs om underlaget för din skatt', 'Lön'] + [_kr(s) for s in salary]
    for cat, items in cats:
        cat_tot = [sum(col) for col in zip(*(a for *_, a in items))]
        L += [cat, f'({len(items)})'] + [_kr(v) for v in cat_tot] + ['']
        if cat in collapsed:
            continue
        for n, _, _, amounts in items:
            L += [n] + [_kr(v) for v in amounts]
    L += ['2 tips till dig', 'Observera', '',
          'Du har valt att göra ett tidigt uttag.', 'Visa',
          'Så har vi räknat', '', 'Om prognosen', 'Visa', '']
    text = '\n'.join(L)
    if policy_ids is not None:
        names = [n for _, items in cats for n, *_ in items]
        text += format_policy_block(list(zip(names, policy_ids)))
    return text
