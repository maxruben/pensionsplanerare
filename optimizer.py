"""Optimeraren för "Planera uttag": syntetiska planer och girig sökning
efter bättre uttagsstrategier (optimize_plan_greedy).
"""


from parsing import Breakpoint, Insurance, ParsedPlan
from calc import (
    _active_at, _add_months, _approx_capital_kr_months, _dur_to_months,
    _is_allman_pension, _monthly_from_new_config, _tax_rate_for_age,
    calculate_plan,
)


def _synth_optimized_plan(configs, template_parsed,
                          age_tax_brackets=None):
    """Bygg ParsedPlan från configs = list av dict{name, orig_ins, start, dur, monthly}.

    Skattefaktor tas från åldersbaserade brackets om age_tax_brackets ges,
    annars från template_parsen (fallback för bakåtkompat).
    """
    # Samla alla bp-datum: alla starts + alla ends + templates bp-datum
    all_dates = set()
    for c in configs:
        if c['start'] is None:
            continue
        all_dates.add(c['start'])
        if c['dur'] is not None:
            end = _add_months(c['start'], _dur_to_months(c['dur']))
            all_dates.add(end)
    for bp in template_parsed.breakpoints:
        all_dates.add(bp.date)
    all_dates = sorted(all_dates)

    birth_y = template_parsed.birth_year
    birth_m = template_parsed.birth_month or 1

    def _age_at(date):
        y, m = date
        if not birth_y:
            return None
        age = y - birth_y
        if m < birth_m:
            age -= 1
        return age

    # Backward-fill skattesats från template (fallback när ingen ålder-modell)
    tmpl_bps = template_parsed.breakpoints
    tmpl_rates = [None] * len(tmpl_bps)
    for i, bp in enumerate(tmpl_bps):
        if bp.before_tax and bp.after_tax is not None and bp.before_tax > 0:
            tmpl_rates[i] = 1.0 - (bp.after_tax / bp.before_tax)
    last_known = None
    for i in reversed(range(len(tmpl_bps))):
        if tmpl_rates[i] is not None:
            last_known = tmpl_rates[i]
        elif last_known is not None:
            tmpl_rates[i] = last_known

    def _tmpl_tax_rate_at(date):
        idx = None
        for i, bp in enumerate(tmpl_bps):
            if bp.date <= date:
                idx = i
            else:
                break
        if idx is None:
            return None
        return tmpl_rates[idx]

    def _tax_rate_at(date):
        if age_tax_brackets is not None:
            age = _age_at(date)
            if age is not None:
                return _tax_rate_for_age(age, age_tax_brackets)
        return _tmpl_tax_rate_at(date)

    def _orig_amount_at(ins, date):
        """Hämta ins.amounts_before_tax vid närmaste tidigare bp i template.
        Returnerar 0 om ins inte har amounts eller om vi är före första bp."""
        if not ins.amounts_before_tax:
            return 0
        idx = None
        for i, bp in enumerate(tmpl_bps):
            if bp.date <= date:
                idx = i
            else:
                break
        if idx is None or idx >= len(ins.amounts_before_tax):
            return 0
        return ins.amounts_before_tax[idx] or 0

    new_bps = []
    for d in all_dates:
        total = 0.0
        for c in configs:
            if not _active_at(d, c['start'], c['dur']):
                continue
            # Oförändrade försäkringar: använd originalets faktiska belopp
            # vid detta datum (som varierar per bp), inte konstant snitt
            if c.get('use_original_amounts'):
                total += _orig_amount_at(c['orig_ins'], d)
            else:
                total += c['monthly']
        total_int = int(round(total))
        rate = _tax_rate_at(d)
        if rate is not None and total_int > 0:
            after = int(round(total_int * (1 - rate)))
        else:
            after = None
        new_bps.append(Breakpoint(date=d, before_tax=total_int, after_tax=after))

    # Insurances i syntetisk plan: kopior med nya start/dur och amounts per bp
    new_ins = []
    for c in configs:
        arr = []
        for d in all_dates:
            if not _active_at(d, c['start'], c['dur']):
                arr.append(0)
                continue
            if c.get('use_original_amounts'):
                arr.append(int(_orig_amount_at(c['orig_ins'], d)))
            else:
                arr.append(int(round(c['monthly'])))
        new_ins.append(Insurance(
            name=c['name'], start=c['start'], duration=c['dur'],
            amounts_before_tax=arr,
        ))

    earliest = min((c['start'] for c in configs if c['start']), default=None)
    return ParsedPlan(
        plan_name=f'FÖRSLAG ({template_parsed.plan_name})',
        insurances=new_ins,
        breakpoints=new_bps,
        birth_year=template_parsed.birth_year,
        birth_month=template_parsed.birth_month,
        earliest_start=earliest or template_parsed.earliest_start,
    )


def _score_plan(synth, sparande, brackets, end_year, growth_pct, growth_mode,
                kvar_idx=1, metric_type='end', min_kvar_floor=None,
                balance=0.5):
    """Räkna slutvärde/min/total för synth-planens Kvar #(kvar_idx+1).
    Högre = bättre.

    metric_type:
      'end'      → slutvärde
      'min'      → lägsta värde över perioden
      'total'    → summa alla år
      'match'    → -Σ(underskott/1000)² + liten vikt på slutvärde
      'balanced' → (1-b) × match-komponent + b × slutvärde/100
                   där b = balance (0.0-1.0). 0.0 = pure match,
                   1.0 = pure slutvärde.

    Om min_kvar_floor är satt och något år går under det → -inf."""
    calc = calculate_plan(
        synth, sparande, brackets, end_year, growth_pct, growth_mode,
    )
    if not calc.yearly:
        return float('-inf')
    attr = f'kvar_{kvar_idx + 1}'
    values = [getattr(y, attr) for y in calc.yearly]
    if min_kvar_floor is not None and min(values) < min_kvar_floor:
        return float('-inf')
    if metric_type == 'end':
        return values[-1]
    if metric_type == 'min':
        return min(values)
    if metric_type == 'total':
        return sum(values)
    if metric_type in ('match', 'balanced'):
        deficit_sum_sq = 0.0
        for m in calc.monthly:
            if m.overskott_man is not None and m.overskott_man < 0:
                d = -m.overskott_man / 1000.0
                deficit_sum_sq += d * d
        match_comp = -deficit_sum_sq
        end_val = values[-1] if values else 0
        end_comp = end_val / 100.0
        if metric_type == 'match':
            # Pure match med minimal tie-breaker på slutvärde
            return match_comp + end_val / 1e6
        b = max(0.0, min(1.0, balance))
        return (1.0 - b) * match_comp + b * end_comp
    return values[-1]


def _generate_options(entry, allman_min_start, start_options,
                      dur_options_fixed, end_year=None):
    """Ge lista av (start, dur)-alternativ för en försäkring. Om end_year
    ges filtreras durations där utbetalningen skulle sluta EFTER end_year
    (icke-livsvariga försäkringar) — pengar som betalas ut efter end_year
    räknas ändå inte i optimeringens score."""
    is_allman = _is_allman_pension(entry['name'])
    is_livet_ut = entry['orig_ins'].duration is None
    # Bygg lista av tillåtna start-datum; för allmän pension, lägg alltid
    # till gränsen själv så vi kan starta exakt på den. Inkludera också
    # försäkringens originalstart så den ALLTID är valbar (även om den
    # ligger utanför standard-rutnätet, t.ex. 2026-12).
    starts = []
    for s in start_options:
        if is_allman and allman_min_start and s < allman_min_start:
            continue
        starts.append(s)
    if is_allman and allman_min_start and allman_min_start not in starts:
        starts.append(allman_min_start)
    orig_start = entry['orig_ins'].start
    if orig_start is not None:
        if not (is_allman and allman_min_start and orig_start < allman_min_start):
            if orig_start not in starts:
                starts.append(orig_start)
    starts = sorted(set(starts))
    opts = []
    for s in starts:
        if is_livet_ut:
            opts.append((s, None))
        else:
            for d in dur_options_fixed:
                # Filtrera durations som skulle sträcka utbetalning efter end_year
                if end_year is not None:
                    end_date = _add_months(s, _dur_to_months(d))
                    # end_date är första månad UTAN utbetalning; senaste
                    # utbetalning är månaden före. Vi vill att senaste
                    # utbetalning ligger senast dec end_year.
                    last_pay = _add_months(end_date, -1)
                    if last_pay[0] > end_year:
                        continue
                opts.append((s, d))
    # Om alla durations filtrerades bort (start är för sent för att rymma
    # kortaste dur), returnera åtminstone kortaste dur för att inte tappa
    # försäkringen helt.
    if not opts and not is_livet_ut and starts and dur_options_fixed:
        opts.append((starts[0], dur_options_fixed[0]))
    return opts


def optimize_plan_greedy(
    base_parsed,
    sparande,
    cost_brackets,
    end_year=None,
    growth_pct=0.0,
    growth_mode='monthly',
    allman_min_start=None,
    start_options=None,
    dur_options_fixed=None,
    kvar_idx=1,
    metric_type='end',
    min_kvar_floor=None,
    age_tax_brackets=None,
    locked_names=None,
    balance=0.5,
    max_passes=8,
    progress_cb=None,
):
    """Föreslå (start, längd) per försäkring greedy för att maximera metric.

    Returnerar (synth_parsed, final_configs, best_score, history).
    """
    if start_options is None:
        # Kvartalsvis 2027-01 till 2032-10 = 24 alternativ
        start_options = []
        for y in range(2027, 2033):
            for m in (1, 4, 7, 10):
                start_options.append((y, m))
    if dur_options_fixed is None:
        dur_options_fixed = [(5, 0), (8, 0), (10, 0), (12, 0), (15, 0), (20, 0)]

    # Bygg initial config från base_parsed
    _locked_init = set(locked_names or ())
    configs = []
    for ins in base_parsed.insurances:
        kapital, avg = _approx_capital_kr_months(ins)
        start = ins.start
        # Tvinga allmän pension att respektera constraint direkt från början —
        # ett minpension-flöde kan innehålla en tidigare start än vad som
        # egentligen är tillåtet. Låsta försäkringar behålls som originalet
        # (om användaren låst en olaglig start är det deras beslut).
        if (allman_min_start is not None and _is_allman_pension(ins.name)
                and start is not None and start < allman_min_start
                and ins.name not in _locked_init):
            start = allman_min_start
        configs.append({
            'name': ins.name,
            'orig_ins': ins,
            'start': start,
            'dur': ins.duration,
            'monthly': avg,
        })

    def make_score(kvar, mtype, floor):
        def _s(cfgs):
            synth = _synth_optimized_plan(cfgs, base_parsed, age_tax_brackets)
            return _score_plan(
                synth, sparande, cost_brackets, end_year,
                growth_pct, growth_mode, kvar, mtype, floor, balance,
            )
        return _s

    total_evals = [0]
    cancelled = [False]

    locked = set(locked_names or ())

    def greedy_loop(configs, score_fn, phase_label=''):
        best_score = score_fn(configs)
        history = [(0, None, None, None, best_score)]
        for pass_idx in range(max_passes):
            changed = False
            for ci, entry in enumerate(configs):
                if entry['name'] in locked:
                    continue
                opts = _generate_options(
                    entry, allman_min_start, start_options,
                    dur_options_fixed, end_year,
                )
                best_local = best_score
                best_choice = None
                for (new_start, new_dur) in opts:
                    if (new_start, new_dur) == (entry['start'], entry['dur']):
                        continue
                    trial_entry = dict(entry)
                    trial_entry['start'] = new_start
                    trial_entry['dur'] = new_dur
                    trial_entry['monthly'] = _monthly_from_new_config(
                        entry['orig_ins'], new_start, new_dur, growth_pct,
                    )
                    trial = list(configs)
                    trial[ci] = trial_entry
                    s = score_fn(trial)
                    total_evals[0] += 1
                    if progress_cb is not None and total_evals[0] % 50 == 0:
                        label = f'{phase_label}{entry["name"]}'
                        cont = progress_cb(
                            pass_idx + 1, ci, label,
                            total_evals[0], best_score,
                        )
                        if cont is False:
                            cancelled[0] = True
                            return configs, best_score, history
                    if s > best_local:
                        best_local = s
                        best_choice = (new_start, new_dur, trial_entry['monthly'])
                if best_choice is not None:
                    new_start, new_dur, new_monthly = best_choice
                    configs[ci] = dict(entry)
                    configs[ci]['start'] = new_start
                    configs[ci]['dur'] = new_dur
                    configs[ci]['monthly'] = new_monthly
                    best_score = best_local
                    history.append((pass_idx + 1, entry['name'],
                                    new_start, new_dur, best_score))
                    changed = True
            if not changed:
                break
        return configs, best_score, history

    # Pilot-pass: om vi har ett golv, kör först "maximera min utan golv" så
    # att vi hamnar i en bra startposition innan vi applicerar golv+metric.
    if min_kvar_floor is not None:
        pilot_score = make_score(kvar_idx, 'min', None)
        configs, pilot_best, _ = greedy_loop(
            configs, pilot_score, phase_label='[pilot] ',
        )
        if cancelled[0]:
            synth = _synth_optimized_plan(configs, base_parsed, age_tax_brackets)
            return synth, configs, pilot_best, []

    # Slutlig pass med användarens val + eventuellt golv
    final_score = make_score(kvar_idx, metric_type, min_kvar_floor)
    configs, best_score, history = greedy_loop(
        configs, final_score, phase_label='',
    )

    # Om golvet fortfarande inte kan uppfyllas, rapportera pilot-bäst istället
    # så användaren får se hur nära vi kommer.
    if best_score == float('-inf') and min_kvar_floor is not None:
        raw_score = make_score(kvar_idx, metric_type, None)(configs)
        best_score = raw_score

    synth = _synth_optimized_plan(configs, base_parsed, age_tax_brackets)
    return synth, configs, best_score, history
