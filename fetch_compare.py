"""Kontroller av hämtade planer: är hämtningen komplett, och vad skiljer
den från en tidigare hämtning av samma plan?

fetch_problems() kontrollerar att beloppen per försäkring summerar till
minpensions egen rad "Summa före skatt" — saknas en försäkring (t.ex. för
att en kategori inte fälldes ut vid hämtningen) går summan inte ihop.

compare_fetches() jämför en ny hämtning med den som redan finns i en flik.

Används av minpension-wizarden innan användaren väljer att ersätta eller
behålla den gamla planen. Försäkringar matchas på försäkringsnummer när
båda hämtningarna har dem — då upptäcks att försäkringar med samma namn
bytt plats på minpension.se (och därmed fått andra #-nummer) i stället för
att det ser ut som att beloppen ändrats. Saknar den gamla hämtningen
nummer matchas på namn, och stora beloppsändringar flaggas med en
upplysning om att ordningen kan ha ändrats.
"""

from parsing import policy_short

# Relativ beloppsändring som räknas som "kraftig". Arvsvinster och
# uppräkningar ger normalt bara några promille.
AMOUNT_CHANGE_THRESHOLD = 0.10


def _fmt_uttag(ins) -> str:
    start = f'{ins.start[0]}-{ins.start[1]:02d}' if ins.start else '?'
    if ins.duration is None:
        dur = 'livet ut'
    else:
        y, m = ins.duration
        dur = f'{y} år' + (f' {m} mån' if m else '')
    return f'{start}, {dur}'


def _monthly_amount(ins):
    """Representativt kr/mån-belopp: största beloppet i planen (None om okänt)."""
    vals = [a for a in (ins.amounts_before_tax or []) if a]
    return max(vals) if vals else None


def _fmt_kr(x) -> str:
    return f'{x:,}'.replace(',', ' ')


def _amount_change(old, new):
    """Text om beloppet ändrats kraftigt, annars None."""
    a, b = _monthly_amount(old), _monthly_amount(new)
    if not a or not b:
        return None
    rel = (b - a) / a
    if abs(rel) < AMOUNT_CHANGE_THRESHOLD:
        return None
    return f'belopp {_fmt_kr(a)} → {_fmt_kr(b)} kr/mån ({rel:+.0%})'


def _label(ins) -> str:
    short = policy_short(ins.policy_id)
    return f'{ins.name} ({short})' if short else ins.name


def compare_fetches(old_parsed, new_parsed) -> list:
    """Returnera en lista med textrader som beskriver viktiga skillnader
    mellan två hämtningar av samma plan. Tom lista = inget att varna för."""
    if old_parsed is None or new_parsed is None:
        return []
    old_ins = list(old_parsed.insurances)
    new_ins = list(new_parsed.insurances)
    msgs = []

    old_by_id = {i.policy_id: i for i in old_ins if i.policy_id}
    new_by_id = {i.policy_id: i for i in new_ins if i.policy_id}

    if old_by_id and new_by_id:
        for pid, n in new_by_id.items():
            o = old_by_id.get(pid)
            if o is None:
                msgs.append(f'{_label(n)}: ny försäkring')
                continue
            changes = []
            if o.name != n.name:
                changes.append(f'har bytt plats på minpension.se (var {o.name})')
            if (o.start, o.duration) != (n.start, n.duration):
                changes.append(f'uttag ändrat {_fmt_uttag(o)} → {_fmt_uttag(n)}')
            amount = _amount_change(o, n)
            if amount:
                changes.append(amount)
            if changes:
                msgs.append(f'{_label(n)}: ' + '; '.join(changes))
        for pid, o in old_by_id.items():
            if pid not in new_by_id:
                msgs.append(f'{_label(o)}: finns inte längre i planen')
        return msgs

    # Den gamla (eller nya) hämtningen saknar försäkringsnummer — jämför på namn
    old_by_name = {i.name: i for i in old_ins}
    flagged_same_name = False
    for n in new_ins:
        o = old_by_name.get(n.name)
        if o is None:
            continue
        changes = []
        if (o.start, o.duration) != (n.start, n.duration):
            changes.append(f'uttag ändrat {_fmt_uttag(o)} → {_fmt_uttag(n)}')
        amount = _amount_change(o, n)
        if amount:
            changes.append(amount)
        if changes:
            msgs.append(f'{_label(n)}: ' + '; '.join(changes))
            if '#' in n.name:
                flagged_same_name = True
    if flagged_same_name:
        msgs.append(
            'Den gamla hämtningen saknar försäkringsnummer. Ändringar för '
            'försäkringar med samma namn (#1, #2 …) kan bero på att '
            'minpension.se ändrat ordningen på dem.'
        )
    return msgs


def _fmt_ym(d) -> str:
    return f'{d[0]}-{d[1]:02d}'


def fetch_problems(parsed) -> list:
    """Returnera textrader om hämtningen verkar ofullständig, annars [].

    Gäller bara planer med belopp per försäkring (hämtade via wizarden) —
    manuellt inklistrad text utan utfällda kategorier saknar sådana belopp
    och ger ingen varning.
    """
    if parsed is None:
        return ['Planen kunde inte tolkas.']
    if not parsed.breakpoints:
        return ['Inga belopp ("Summa före skatt") hittades på sidan.']
    insurances = list(parsed.insurances)
    with_amounts = [i for i in insurances if any(a is not None for a in i.amounts_before_tax)]
    if not with_amounts:
        return []
    problems = []
    missing = [i.name for i in insurances if i not in with_amounts]
    if missing:
        problems.append('Belopp saknas för: ' + ', '.join(missing) + '.')

    salary = parsed.category_totals.get('lön') or []
    bad = []
    for k, bp in enumerate(parsed.breakpoints):
        if bp.before_tax is None:
            continue
        total = sum(
            (i.amounts_before_tax[k] or 0) for i in insurances
            if k < len(i.amounts_before_tax)
        )
        if k < len(salary) and salary[k]:
            total += salary[k]
        # Tolerans för avrundning: 1 kr per försäkring
        if abs(bp.before_tax - total) > len(insurances):
            bad.append((bp.date, bp.before_tax - total))
    if bad:
        date, diff = bad[0]
        problems.append(
            f'Försäkringarnas belopp summerar inte till minpensions "Summa före '
            f'skatt" för {len(bad)} av {len(parsed.breakpoints)} perioder '
            f'(t.ex. {_fmt_ym(date)}: {_fmt_kr(abs(diff))} kr '
            f'{"saknas" if diff > 0 else "för mycket"}).'
        )
    return problems
