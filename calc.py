"""Beräkningskärnan: kassaflöde per månad/år (calculate_plan), utgifter per
ålder (cost), approximation för ändrade försäkringar
(_monthly_from_new_config) och belopp per försäkring.

Ren beräkning utan GUI. END_AGE ("Räkna till ålder") är ett modulvärde som
appen sätter (calc.END_AGE = …) och calculate_plan läser. Modellen beskrivs
i BERAKNINGAR.md.
"""

from dataclasses import dataclass, field
from typing import Optional

from parsing import Breakpoint, Insurance, ParsedPlan


# Födelseår som används för åldersberäkning när planen saknar födelsedatum
# (godtyckligt valt; riktiga planer från minpension.se har alltid ett eget).
FALLBACK_BIRTH_YEAR = 1960

# Simuleringen räknar till och med året personen fyller END_AGE. Värdet styrs
# av fältet "Räkna till ålder" i huvudfönstret (sparas i planfilen) och hålls
# i synk med fältet av PensionPlannerApp._sync_end_age.
DEFAULT_END_AGE = 90
MIN_END_AGE = 70
MAX_END_AGE = 110
END_AGE = DEFAULT_END_AGE


# ---------------------------------------------------------------------------
# Beräkningskärna
# ---------------------------------------------------------------------------

@dataclass
class MonthlyRow:
    year: int
    month: int
    age: int
    before_tax: Optional[int]
    after_tax: Optional[int]
    utgifter: int
    overskott_man: int
    overskott_ar: Optional[int] = None


@dataclass
class YearlyRow:
    year: int
    age: int
    overskott_ar: int
    utgifter_man: int  # månadskostnad enligt brytpunkter för åldern detta år
    acc_1: float
    kvar_1: float
    acc_2: float
    kvar_2: float
    acc_3: float
    kvar_3: float


@dataclass
class CalculatedPlan:
    monthly: list = field(default_factory=list)
    yearly: list = field(default_factory=list)


def cost(age: int, brackets: list) -> int:
    """Returnerar månadskostnad för given ålder utifrån brytpunkter.

    brackets = [(63, 24000), (70, 28000), ...] sorterat stigande på ålder.
    Hittar minsta brytpunkt där age <= brytpunkt-åldern.
    """
    for limit_age, cost_value in brackets:
        if age <= limit_age:
            return cost_value
    return brackets[-1][1] if brackets else 0


def calculate_plan(
    parsed: ParsedPlan,
    sparande: float,
    cost_brackets: list,
    end_year: int = None,
    growth_pct: float = 0.0,
    growth_mode: str = 'monthly',
) -> CalculatedPlan:
    """Beräkna månadsrader och årssummering.

    end_year: sista året i prognosen. Default = året då personen fyller
    END_AGE ("Räkna till ålder", normalt 90), annars 2053 som fallback.
    growth_pct: årlig procentuell tillväxt på kvarvarande sparande (kvar #1-3).
    Tillämpas månadsvis (1/12 per månad). 0.0 = ingen tillväxt.
    growth_mode: 'monthly' (diff + ränta varje månad, regler per månad) eller
    'yearly' (ränta månadsvis, diff vid årets slut, regler per år).
    """
    start_year = parsed.earliest_start[0] if parsed.earliest_start else 2027
    earliest_start = parsed.earliest_start
    birth_year = parsed.birth_year
    birth_month = parsed.birth_month
    breakpoints = parsed.breakpoints

    if end_year is None:
        end_year = (birth_year + END_AGE) if birth_year else 2053

    result = CalculatedPlan()

    # Förbered breakpoints sorterade på datum (de bör redan vara det)
    sorted_bp = sorted(breakpoints, key=lambda b: b.date)

    # Hitta första breakpoint med värde (för "första-uttaget"-fyllning)
    first_before = next((bp.before_tax for bp in sorted_bp if bp.before_tax is not None), None)
    first_after = next((bp.after_tax for bp in sorted_bp if bp.after_tax is not None), None)

    # Pass 1: månadsrader (hoppa över månader före tidigaste utbetalning)
    for year in range(start_year, end_year + 1):
        for month in range(1, 13):
            if earliest_start and (year, month) < earliest_start:
                continue
            if birth_year and birth_month:
                if month >= birth_month:
                    age = year - birth_year
                else:
                    age = year - birth_year - 1
            else:
                age = year - FALLBACK_BIRTH_YEAR

            before_val = None
            after_val = None
            for bp in sorted_bp:
                if bp.date <= (year, month):
                    if bp.before_tax is not None:
                        before_val = bp.before_tax
                    if bp.after_tax is not None:
                        after_val = bp.after_tax
                else:
                    break

            if earliest_start and (year, month) >= earliest_start:
                if before_val is None:
                    before_val = first_before
                if after_val is None:
                    after_val = first_after

            utgifter = cost(age, cost_brackets)

            if earliest_start and (year, month) < earliest_start:
                overskott_man = 0
            else:
                eff_after = after_val if after_val is not None else 0
                overskott_man = eff_after - utgifter

            result.monthly.append(MonthlyRow(
                year=year, month=month, age=age,
                before_tax=before_val, after_tax=after_val,
                utgifter=utgifter, overskott_man=overskott_man,
            ))

    # Pass 2: årssummering + sätt overskott_ar på decemberraderna.
    monthly_rate = (growth_pct / 100.0) / 12.0 if growth_pct > 0 else 0.0
    use_monthly = growth_mode == 'monthly'
    acc1 = 0.0
    acc2 = 0.0
    acc3 = 0.0
    kvar1 = float(sparande)
    kvar2 = float(sparande)
    kvar3 = float(sparande)
    for year in range(start_year, end_year + 1):
        year_rows = [m for m in result.monthly if m.year == year]
        year_sum = sum(m.overskott_man for m in year_rows)
        for m in year_rows:
            if m.month == 12:
                m.overskott_ar = year_sum

        age_for_year = (year - birth_year) if birth_year else (year - FALLBACK_BIRTH_YEAR)
        utgifter_man = cost(age_for_year, cost_brackets)

        if use_monthly:
            # Månadsvis: ränta + diff per månad, regler per månad
            for m in year_rows:
                if monthly_rate > 0:
                    kvar1 *= (1.0 + monthly_rate)
                    kvar2 *= (1.0 + monthly_rate)
                    kvar3 *= (1.0 + monthly_rate)
                diff = m.overskott_man
                acc1 += diff
                kvar1 += diff
                if diff < 0:
                    acc2 += diff
                    acc3 += diff
                    kvar2 += diff
                    kvar3 += diff
                else:
                    acc3 += diff / 2
                    kvar3 += diff / 2
        else:
            # Årsvis: ränta månadsvis, diff vid årets slut, regler per år
            if monthly_rate > 0 and year_rows:
                factor = (1.0 + monthly_rate) ** len(year_rows)
                kvar1 *= factor
                kvar2 *= factor
                kvar3 *= factor
            acc1 += year_sum
            kvar1 += year_sum
            if year_sum < 0:
                acc2 += year_sum
                acc3 += year_sum
                kvar2 += year_sum
                kvar3 += year_sum
            else:
                acc3 += year_sum / 2
                kvar3 += year_sum / 2

        result.yearly.append(YearlyRow(
            year=year, age=age_for_year, overskott_ar=year_sum,
            utgifter_man=utgifter_man,
            acc_1=acc1, kvar_1=kvar1,
            acc_2=acc2, kvar_2=kvar2,
            acc_3=acc3, kvar_3=kvar3,
        ))

    return result


# ---------------------------------------------------------------------------
# Greedy-optimering av (start, längd) per försäkring
# ---------------------------------------------------------------------------

# Namn-fragment som indikerar "allmän pension" (Inkomst- + Premiepension).
# Dessa har en tidigast-tillåten startpunkt (3 år före riktålder).
_ALLMAN_PENSION_HINTS = ('inkomstpension', 'premiepension', 'tilläggspension')


def _is_allman_pension(name: str) -> bool:
    n = (name or '').lower()
    return any(h in n for h in _ALLMAN_PENSION_HINTS)


def _riktalder_for_birth(birth_year):
    """Riktålder för svenska pensionssystemet baserat på födelseår.
    Baserat på 2026-reformen; framtida värden är prognoser."""
    if birth_year is None:
        return None
    if birth_year <= 1958:
        return 65
    if birth_year <= 1960:
        return 66
    if birth_year <= 1966:
        return 67
    if birth_year <= 1980:
        return 68
    return 69


def _earliest_allman_from_birth(birth_year, birth_month):
    """Tidigast tillåtet uttag av Inkomst-/Premiepension = riktålder - 3 år.
    Räknat från personens födelsemånad."""
    r = _riktalder_for_birth(birth_year)
    if r is None:
        return None
    tidigast_age = r - 3
    yr = birth_year + tidigast_age
    return (yr, birth_month or 1)


def _dur_to_months(dur):
    """(år, mån) -> antal månader. None => None (Livet ut)."""
    if dur is None:
        return None
    y, m = dur
    return int(y) * 12 + int(m)


def _months_to_dur(m):
    if m is None:
        return None
    return (m // 12, m % 12)


def _add_months(date, months):
    y, mo = date
    total = (y * 12 + (mo - 1)) + months
    return (total // 12, total % 12 + 1)


def _date_le(a, b):
    return a <= b


def _active_at(date, start, dur):
    """Är försäkringen aktiv vid `date` givet start + dur (None = livet ut)?"""
    if start is None:
        return False
    if date < start:
        return False
    if dur is None:
        return True
    end = _add_months(start, _dur_to_months(dur))
    return date < end


def _approx_capital_kr_months(ins):
    """Approximera försäkringens 'kapital' som kr·månader baserat på
    original amounts_before_tax. Används för att skala om beloppet vid ny dur.

    Returnerar (kapital_kr_manader, snitt_manadsbelopp).
    """
    if not ins.amounts_before_tax:
        return 0, 0
    positive = [a for a in ins.amounts_before_tax if a and a > 0]
    if not positive:
        return 0, 0
    avg_monthly = sum(positive) / len(positive)
    dur_m = _dur_to_months(ins.duration)
    if dur_m and dur_m > 0:
        return avg_monthly * dur_m, avg_monthly
    # Livet ut: uppskatta baserat på ~25 år (89 - 64 typiskt)
    return avg_monthly * 25 * 12, avg_monthly


def _monthly_from_new_config(orig_ins, new_start, new_dur, growth_pct=0.0):
    """Beräkna nytt konstant månadsbelopp för orig_ins vid ny (start, dur).

    Kapital-bevarande + tillväxts-medveten: om vi skjuter starten framåt
    ligger kapitalet kvar och växer med growth_pct % per år. Nytt månadsbelopp
    = kapital × (1+g)^delay_år / nya_månader.

    Livet ut: skala snitt-månadsbelopp med (1+g)^delay_år (utan dur-effekt).
    """
    kapital, avg = _approx_capital_kr_months(orig_ins)
    # Tillväxts-faktor mellan original-start och ny start.
    g = growth_pct / 100.0 if growth_pct else 0.0
    delay_months = 0
    if orig_ins.start is not None and new_start is not None:
        delay_months = ((new_start[0] - orig_ins.start[0]) * 12
                        + (new_start[1] - orig_ins.start[1]))
    growth_factor = (1.0 + g) ** (delay_months / 12.0) if g else 1.0

    if new_dur is None:
        # Livet ut: skala snitt-beloppet med tillväxten
        return avg * growth_factor
    new_m = _dur_to_months(new_dur)
    if not new_m or new_m <= 0:
        return 0
    if orig_ins.duration is None:
        # Original var Livet ut, förkortas till fast dur → behåll snitt-nivå
        # och skala med tillväxten (approximerar större avsluts-boost)
        return avg * growth_factor
    return kapital * growth_factor / new_m


# Bakåtkompatibel wrapper — används inte längre men behållen ifall något
# externt anropar den.
def _monthly_from_new_dur(orig_ins, new_dur):
    return _monthly_from_new_config(orig_ins, orig_ins.start, new_dur, 0.0)


def _parsed_plan_to_dict(p):
    """Serialisera en ParsedPlan (för sparande av SIM-planer i state)."""
    return {
        'plan_name': p.plan_name,
        'birth_year': p.birth_year,
        'birth_month': p.birth_month,
        'earliest_start': list(p.earliest_start) if p.earliest_start else None,
        'insurances': [
            {
                'name': ins.name,
                'start': list(ins.start) if ins.start else None,
                'duration': list(ins.duration) if ins.duration else None,
                'amounts_before_tax': list(ins.amounts_before_tax),
                'policy_id': ins.policy_id,
            }
            for ins in p.insurances
        ],
        'breakpoints': [
            {
                'date': list(bp.date),
                'before_tax': bp.before_tax,
                'after_tax': bp.after_tax,
            }
            for bp in p.breakpoints
        ],
    }


def _dict_to_parsed_plan(d):
    """Deserialisera en ParsedPlan från dict (state-load för SIM-planer)."""
    return ParsedPlan(
        plan_name=d.get('plan_name', ''),
        birth_year=d.get('birth_year'),
        birth_month=d.get('birth_month'),
        earliest_start=tuple(d['earliest_start']) if d.get('earliest_start') else None,
        insurances=[
            Insurance(
                name=i.get('name', ''),
                start=tuple(i['start']) if i.get('start') else None,
                duration=tuple(i['duration']) if i.get('duration') else None,
                amounts_before_tax=list(i.get('amounts_before_tax') or []),
                policy_id=i.get('policy_id') or '',
            )
            for i in d.get('insurances', [])
        ],
        breakpoints=[
            Breakpoint(
                date=tuple(b['date']),
                before_tax=b.get('before_tax'),
                after_tax=b.get('after_tax'),
            )
            for b in d.get('breakpoints', [])
        ],
    )


def _tax_rate_for_age(age, age_tax_brackets):
    """Returnerar skattesats (0-1) för given ålder från åldersbrackets.
    Brackets format: [(upp_till_ålder, pct), …], sorterade stigande.
    Sista bracketen fångar alla högre åldrar."""
    if not age_tax_brackets:
        return None
    for upper, pct in age_tax_brackets:
        if age <= upper:
            return pct / 100.0
    return age_tax_brackets[-1][1] / 100.0


# Default åldersbaserade skattesatser för pension (grov approximation)
# Före riktålder + 1: normal pensions-skatt.
# Från år man fyller 66 (grundavdrag börjar höjas).
# Från 1 jan året efter man fyller 67 (dvs 68 hela året): förhöjt grundavdrag → mycket lägre skatt.
DEFAULT_AGE_TAX_BRACKETS = [(65, 30), (67, 20), (99, 10)]


# ---------------------------------------------------------------------------
# Formatering
# ---------------------------------------------------------------------------

def fmt_kr(x) -> str:
    """Formatera tal med mellanslag som tusenavdelare, inga decimaler."""
    if x is None or x == '':
        return ''
    try:
        return f"{round(float(x)):,}".replace(',', '\xa0')
    except (ValueError, TypeError):
        return str(x)


def insurance_payout_totals(parsed, end_age):
    """Totalt beräknad utbetalning per försäkring fram till planens slut.

    Returnerar en lista parallell med parsed.insurances där varje element är
    (före_skatt, efter_skatt) i kr, eller None när försäkringen saknar
    belopp per brytpunkt. efter_skatt är None om planen saknar skatteuppgift.

    Räknar på samma sätt som vyn "Inkomst per försäkring" (hovra över sista
    kolumnen): månadsbeloppet vid varje brytpunkt gäller till nästa
    brytpunkt, och sista perioden löper till december det år personen
    fyller end_age. Efter skatt är ett estimat: före skatt × planens
    skattefaktor per brytpunkt.
    """
    insurances = parsed.insurances
    result = [None] * len(insurances)
    all_bps = parsed.breakpoints
    if not all_bps or not any(ins.amounts_before_tax for ins in insurances):
        return result

    # Hoppa över brytpunkter före första pensionsutbetalningen (lön-perioden)
    start_idx = 0
    if parsed.earliest_start:
        start_idx = next(
            (i for i, bp in enumerate(all_bps)
             if bp.date >= parsed.earliest_start), 0,
        )
    bps = all_bps[start_idx:]
    n = len(bps)

    # Skattefaktor per brytpunkt; saknas efter-skatt används nästa kända
    multipliers = [None] * n
    for i, bp in enumerate(bps):
        if bp.before_tax and bp.after_tax is not None and bp.before_tax > 0:
            multipliers[i] = bp.after_tax / bp.before_tax
    last_known = None
    for i in reversed(range(n)):
        if multipliers[i] is not None:
            last_known = multipliers[i]
        elif last_known is not None:
            multipliers[i] = last_known
    has_tax = any(m is not None for m in multipliers)

    if parsed.birth_year:
        plan_end = (parsed.birth_year + end_age, 12)
    else:
        plan_end = (bps[-1].date[0] + 30, bps[-1].date[1])

    def _months(d1, d2):
        return (d2[0] - d1[0]) * 12 + (d2[1] - d1[1])

    period_months = [
        _months(bps[k].date, bps[k + 1].date) if k < n - 1
        else max(0, _months(bps[k].date, plan_end))
        for k in range(n)
    ]

    for idx, ins in enumerate(insurances):
        if not ins.amounts_before_tax:
            continue
        amounts = list(ins.amounts_before_tax[start_idx:])
        before = 0
        after = 0
        for k in range(n):
            amt = amounts[k] if k < len(amounts) else None
            if amt is None:
                continue
            before += amt * period_months[k]
            if multipliers[k] is not None:
                after += round(amt * multipliers[k]) * period_months[k]
        result[idx] = (round(before), round(after) if has_tax else None)
    return result


def _insurance_active_in_year(ins, year: int) -> bool:
    """Returnerar True om försäkringen betalar ut någon gång under det givna året."""
    if not ins.start:
        return False
    sy = ins.start[0]
    if year < sy:
        return False
    if ins.duration is None:
        return True  # Livsvarigt
    sm = ins.start[1]
    dy, dm = ins.duration
    last_idx = sy * 12 + sm + dy * 12 + dm - 1
    last_year = (last_idx - 1) // 12
    return year <= last_year


def _insurance_active_in_month(ins, year: int, month: int) -> bool:
    """Är försäkringen aktiv under given (år, månad)?"""
    if not ins.start:
        return False
    sy, sm = ins.start
    first_idx = sy * 12 + sm
    if ins.duration is None:
        last_idx = 10**9
    else:
        dy, dm = ins.duration
        last_idx = first_idx + dy * 12 + dm - 1
    m_idx = year * 12 + month
    return first_idx <= m_idx <= last_idx


def _insurance_months_in_year(ins, year: int) -> int:
    """Antal månader (0-12) som försäkringen är aktiv under det givna året."""
    if not ins.start:
        return 0
    sy, sm = ins.start
    first_idx = sy * 12 + sm
    if ins.duration is None:
        last_idx = (year + 1) * 12  # +1 month past year-end → garanterar 12 om aktiv
    else:
        dy, dm = ins.duration
        last_idx = first_idx + dy * 12 + dm - 1
    year_first = year * 12 + 1
    year_last = year * 12 + 12
    active_first = max(first_idx, year_first)
    active_last = min(last_idx, year_last)
    return max(0, active_last - active_first + 1)


def _yearly_per_insurance_amounts(parsed, year: int):
    """Beräkna månadsbelopp (före och efter skatt) per försäkring för ett år.

    Returnerar lista av dictar:
      {'idx', 'name', 'months', 'before_mo', 'after_mo',
       'before_mo_max', 'after_mo_max', 'varies'}
    för försäkringar med per-brytpunkt-data (`amounts_before_tax`) som är
    aktiva minst en månad under året. Tomt om planen saknar data.

    before_mo/after_mo är det lägsta månadsbeloppet under året; *_mo_max är
    det högsta. 'varies' är True om beloppet ändras under året (då skiljer
    min och max). Skattesats backward-fylls från nästa kända brytpunkt
    (samma logik som i Inkomst per försäkring-vyn).
    """
    if not parsed or not parsed.insurances or not parsed.breakpoints:
        return []
    bps = parsed.breakpoints
    n = len(bps)

    tax_rates = [None] * n
    for i, bp in enumerate(bps):
        if bp.before_tax and bp.after_tax is not None and bp.before_tax > 0:
            tax_rates[i] = 1.0 - (bp.after_tax / bp.before_tax)
    last_known = None
    for i in reversed(range(n)):
        if tax_rates[i] is not None:
            last_known = tax_rates[i]
        elif last_known is not None:
            tax_rates[i] = last_known
    net_mult = [
        (1.0 - r) if r is not None else None for r in tax_rates
    ]

    bp_month_idx = [
        (bp.date[0] * 12 + bp.date[1]) if bp.date else None for bp in bps
    ]

    results = []
    for idx, ins in enumerate(parsed.insurances):
        if not ins.amounts_before_tax or not ins.start:
            continue
        sy, sm = ins.start
        first_idx = sy * 12 + sm
        if ins.duration is None:
            last_idx = 10**9
        else:
            dy, dm = ins.duration
            last_idx = first_idx + dy * 12 + dm - 1

        monthly_before = []  # list of (before_amt, after_amt) per active month
        monthly_after = []
        amts = ins.amounts_before_tax
        for m in range(1, 13):
            month_idx = year * 12 + m
            if month_idx < first_idx or month_idx > last_idx:
                continue
            bp_idx = None
            for i, bmi in enumerate(bp_month_idx):
                if bmi is not None and bmi <= month_idx:
                    bp_idx = i
                else:
                    break
            if bp_idx is None or bp_idx >= len(amts):
                continue
            amt = amts[bp_idx]
            if amt is None:
                continue
            monthly_before.append(amt)
            mult = net_mult[bp_idx]
            monthly_after.append(round(amt * mult) if mult is not None else amt)
        if not monthly_before:
            continue
        b_min, b_max = min(monthly_before), max(monthly_before)
        a_min, a_max = min(monthly_after), max(monthly_after)
        results.append({
            'idx': idx, 'name': ins.name, 'months': len(monthly_before),
            'before_mo': b_min, 'after_mo': a_min,
            'before_mo_max': b_max, 'after_mo_max': a_max,
            'varies': (b_min != b_max),
        })
    return results


def _monthly_per_insurance_amounts(parsed, year: int, month: int):
    """Som _yearly_per_insurance_amounts men för en enda månad.

    Returnerar samma struktur — `months` är alltid 1, min == max för
    månadsbeloppen (ingen variation inom en månad).
    """
    if not parsed or not parsed.insurances or not parsed.breakpoints:
        return []
    bps = parsed.breakpoints
    n = len(bps)

    tax_rates = [None] * n
    for i, bp in enumerate(bps):
        if bp.before_tax and bp.after_tax is not None and bp.before_tax > 0:
            tax_rates[i] = 1.0 - (bp.after_tax / bp.before_tax)
    last_known = None
    for i in reversed(range(n)):
        if tax_rates[i] is not None:
            last_known = tax_rates[i]
        elif last_known is not None:
            tax_rates[i] = last_known
    net_mult = [
        (1.0 - r) if r is not None else None for r in tax_rates
    ]

    bp_month_idx = [
        (bp.date[0] * 12 + bp.date[1]) if bp.date else None for bp in bps
    ]
    month_idx = year * 12 + month

    # Hitta brytpunkten som gäller för denna månad
    bp_idx = None
    for i, bmi in enumerate(bp_month_idx):
        if bmi is not None and bmi <= month_idx:
            bp_idx = i
        else:
            break
    if bp_idx is None:
        return []

    results = []
    for idx, ins in enumerate(parsed.insurances):
        if not ins.amounts_before_tax or not ins.start:
            continue
        if not _insurance_active_in_month(ins, year, month):
            continue
        amts = ins.amounts_before_tax
        if bp_idx >= len(amts):
            continue
        amt = amts[bp_idx]
        if amt is None:
            continue
        mult = net_mult[bp_idx]
        after_amt = round(amt * mult) if mult is not None else amt
        results.append({
            'idx': idx, 'name': ins.name, 'months': 1,
            'before_mo': amt, 'after_mo': after_amt,
            'before_mo_max': amt, 'after_mo_max': after_amt,
            'varies': False,
        })
    return results


def _monthly_insurance_changes(parsed, year: int, month: int):
    """Returnera lista av (namn, delta_kr) för försäkringar som ändras
    från föregående månad. Positiv delta = börjar/ökar, negativ = slutar/minskar.

    Skattereglering ingår inte — bara ändringar i before_tax-beloppet per
    försäkring (dvs verkliga försäkrings-händelser).
    """
    cur = _monthly_per_insurance_amounts(parsed, year, month)
    prev_year = year if month > 1 else year - 1
    prev_month = month - 1 if month > 1 else 12
    prev = _monthly_per_insurance_amounts(parsed, prev_year, prev_month)
    cur_by_idx = {r['idx']: r['before_mo'] for r in cur}
    prev_by_idx = {r['idx']: r['before_mo'] for r in prev}
    # Namn per idx (från cur eller prev — samma insurances-lista)
    name_by_idx = {r['idx']: r['name'] for r in cur}
    for r in prev:
        name_by_idx.setdefault(r['idx'], r['name'])
    all_idx = set(cur_by_idx) | set(prev_by_idx)
    changes = []
    for idx in all_idx:
        c = cur_by_idx.get(idx, 0)
        p = prev_by_idx.get(idx, 0)
        if c != p:
            changes.append((name_by_idx[idx], c - p))
    # Sortera på störst absolutbelopp först
    changes.sort(key=lambda x: -abs(x[1]))
    return changes
