"""CompareWindow: fönstret "Jämför planer" (graf, tabell, rankning, mix,
brytpunkt & vård).
"""

import tkinter as tk
from tkinter import messagebox, ttk

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.offsetbox import (
    AnnotationBbox, DrawingArea, HPacker, TextArea, VPacker,
)
from matplotlib.patches import Circle
from matplotlib.ticker import FuncFormatter

import app_common
from parsing import Breakpoint, Insurance, ParsedPlan
from app_common import COMPARE_COLORS, KVAR_LABELS
from calc import (
    _monthly_insurance_changes, _monthly_per_insurance_amounts,
    calculate_plan, fmt_kr,
)


class CompareWindow:
    """Toplevel-fönster som överlagrar Kvar-linjer från flera planer för jämförelse."""

    LINESTYLES = [':', '-', '--']  # Kvar #1=prickad, #2=heldragen, #3=streckad

    def __init__(self, app):
        self.app = app
        self.top = tk.Toplevel(app.root)
        self.top.title("Jämför planer")
        self._apply_initial_geometry()
        self.top.protocol('WM_DELETE_WINDOW', self._on_close)

        # State som speglas i .pension_planner_state.json
        cs = app._compare_state or {}
        saved_plans = set(cs.get('plans') or [])
        show_kvar_saved = cs.get('show_kvar') or [True, False, False]

        self.plan_vars = {}  # plan_name → BooleanVar
        for tab in app.tabs:
            name = tab.parsed.plan_name if (tab.parsed and tab.parsed.plan_name) else ''
            if not name:
                continue
            # Defaulta till markerad om inget tidigare sparat, annars sparat värde
            default = (name in saved_plans) if saved_plans else True
            self.plan_vars[name] = tk.BooleanVar(value=default)

        self.kvar_vars = [
            tk.BooleanVar(value=bool(show_kvar_saved[i]) if i < len(show_kvar_saved) else False)
            for i in range(3)
        ]

        # Gemensam slutårs-variabel för Rankning + Mix, sparad i state-filen
        # (0 = automatisk = sista året i valda planer)
        saved_end_year = 0
        try:
            saved_end_year = int(app._read_state().get('compare_end_year', 0) or 0)
        except (ValueError, AttributeError, tk.TclError):
            saved_end_year = 0
        self.compare_end_year_var = tk.IntVar(value=saved_end_year)
        self.compare_end_year_var.trace_add(
            'write', lambda *_: self._on_compare_end_year_change(),
        )

        # Gemensam kvar-strategi för Rankning + Mix, sparad i state-filen
        # (0=Spara allt, 1=Spara inget, 2=Spara hälften)
        saved_kvar = 1
        try:
            saved_kvar = int(app._read_state().get('compare_kvar_strategy', 1))
            if saved_kvar not in (0, 1, 2):
                saved_kvar = 1
        except (ValueError, AttributeError, tk.TclError):
            saved_kvar = 1
        self.compare_kvar_var = tk.IntVar(value=saved_kvar)
        self.compare_kvar_var.trace_add(
            'write', lambda *_: self._on_compare_kvar_change(),
        )

        # Mix-tab state — nollställs vid varje familj-byte i _rebuild_mix_family_info
        # _mix_source_vars: (name, occ) → StringVar med 'Mixa' eller display-namnet
        # för en av family-planerna (används för att låsa försäkringen till just
        # den planens värde).
        self._mix_source_vars = {}
        self._mix_current_varying = []
        self._mix_current_n_source = 0
        self._mix_current_family_tabs = []
        self._last_mix_results = None
        self._last_mix_family_tabs = None
        self._last_mix_varying_keys = None
        self._mix_min_year = 2020
        self._mix_max_year = 2100

        # Brytpunkt & vård: ålder då extra vårdkostnad antas börja (sparas i state)
        saved_care_age = 85
        try:
            saved_care_age = int(app._read_state().get('care_from_age', 85))
        except (ValueError, AttributeError, tk.TclError):
            saved_care_age = 85
        self.care_from_age_var = tk.IntVar(value=saved_care_age)

        self._build_layout()
        self._lines = []  # alla ritade Line2D
        self._line_meta = []  # parallell lista med dicts {plan_name, k_idx, calc}
        self.hover_line = None
        self.hover_text = None
        self._sync_preset_combo_to_selection()
        self._redraw()
        self._render_monthly_income()
        self._rebuild_insurance_matrix()
        self._rebuild_ranking()
        self._rebuild_mix_families()

    def _build_layout(self):
        # Vänster panel: checkboxar för planer + Kvar #
        left = ttk.Frame(self.top, padding=8)
        left.pack(side='left', fill='y')

        # Presets: namngivna grupper av planer + Kvar #
        ttk.Label(
            left, text="Preset:", font=('TkDefaultFont', 9, 'bold'),
        ).pack(anchor='w')
        preset_row = ttk.Frame(left)
        preset_row.pack(anchor='w', pady=(2, 4), fill='x')
        self.preset_var = tk.StringVar(value='')
        self.preset_combo = ttk.Combobox(
            preset_row, textvariable=self.preset_var, state='readonly', width=22,
        )
        self.preset_combo.pack(side='left')
        self.preset_combo.bind('<<ComboboxSelected>>', self._on_preset_selected)
        preset_btns = ttk.Frame(left)
        preset_btns.pack(anchor='w', pady=(0, 8), fill='x')
        ttk.Button(
            preset_btns, text='Spara som...', command=self._save_preset, width=12,
        ).pack(side='left', padx=(0, 4))
        ttk.Button(
            preset_btns, text='Ta bort', command=self._delete_preset, width=10,
        ).pack(side='left')
        self._refresh_preset_combo()

        ttk.Separator(left, orient='horizontal').pack(fill='x', pady=4)

        ttk.Label(left, text="Välj planer:", font=('TkDefaultFont', 9, 'bold')).pack(anchor='w')
        self._plans_frame = ttk.Frame(left)
        self._plans_frame.pack(anchor='w', pady=(2, 8), fill='x')
        plans_frame = self._plans_frame
        # Spara checkbox-ordningen så range-operationer kan slå upp index → namn
        self._plan_names_ordered = list(self.plan_vars.keys())
        self._anchor_idx = None  # senaste klickade plan (för shift+klick-range)
        # Bakgrundsfärg för left-panel (används för "släckt" färg-svab)
        try:
            neutral_bg = plans_frame.cget('background') or '#f0f0f0'
        except tk.TclError:
            neutral_bg = '#f0f0f0'
        self._plans_neutral_bg = neutral_bg
        self._plan_color_swatches = {}  # plan_name → tk.Label

        for i, name in enumerate(self._plan_names_ordered):
            self._add_plan_row(name, i)

        ttk.Label(
            left,
            text="Tips: Shift+vänsterklick = markera intervall, "
                 "Shift+högerklick = avmarkera intervall",
            font=('TkDefaultFont', 8), foreground='#666',
            wraplength=200, justify='left',
        ).pack(anchor='w', pady=(0, 4))

        ttk.Separator(left, orient='horizontal').pack(fill='x', pady=4)

        ttk.Label(left, text="Visa graf:", font=('TkDefaultFont', 9, 'bold')).pack(anchor='w')
        kvar_frame = ttk.Frame(left)
        kvar_frame.pack(anchor='w', pady=(2, 8), fill='x')
        for i, var in enumerate(self.kvar_vars):
            cb = ttk.Checkbutton(
                kvar_frame, text=KVAR_LABELS[i], variable=var,
                command=self._on_selection_change,
            )
            cb.pack(anchor='w')

        ttk.Label(
            left,
            text=f"(Prickad = {KVAR_LABELS[0]}, "
                 f"heldragen = {KVAR_LABELS[1]}, "
                 f"streckad = {KVAR_LABELS[2]})",
            font=('TkDefaultFont', 8), foreground='#666',
            wraplength=180, justify='left',
        ).pack(anchor='w')

        # Höger panel: notebook med Graf + Försäkringar-jämförelse
        right = ttk.Frame(self.top)
        right.pack(side='left', fill='both', expand=True)

        # Accent-stil för Räkna mix-knappen när mix-resultatet är föråldrat
        try:
            _style = ttk.Style()
            _style.configure(
                'Accent.TButton', background='#f39c12', foreground='#000',
            )
            _style.map(
                'Accent.TButton',
                background=[('active', '#e67e22'), ('!disabled', '#f39c12')],
            )
        except tk.TclError:
            pass
        self._mix_stale = False

        self.right_notebook = ttk.Notebook(right)
        self.right_notebook.pack(fill='both', expand=True)

        # Flik 1: Graf
        graph_tab = ttk.Frame(self.right_notebook)
        self.right_notebook.add(graph_tab, text='Graf')
        self.fig = Figure(figsize=(9, 6), dpi=100)
        self.ax = self.fig.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.fig, master=graph_tab)
        self.canvas.get_tk_widget().pack(fill='both', expand=True)
        self.canvas.mpl_connect('motion_notify_event', self._on_hover)
        self.canvas.mpl_connect('axes_leave_event', self._on_leave)
        self.canvas.mpl_connect('figure_leave_event', self._on_leave)
        # Position-läsare under grafen (samma stil som i huvudfönstret)
        self.pos_label = ttk.Label(
            graph_tab, text='', anchor='w',
            font=('TkDefaultFont', 9), foreground='#555',
        )
        self.pos_label.pack(fill='x', pady=(2, 0))

        # Flik 2: Månadsinkomst (månad-för-månad pensionsutbetalning per plan)
        monthly_tab = ttk.Frame(self.right_notebook)
        self.right_notebook.add(monthly_tab, text='Månadsinkomst')
        m_top = ttk.Frame(monthly_tab, padding=(6, 4, 6, 2))
        m_top.pack(fill='x')
        ttk.Label(
            m_top, text='Visa:',
            font=('TkDefaultFont', 9, 'bold'),
        ).pack(side='left', padx=(0, 6))
        self.monthly_tax_var = tk.StringVar(value='after')
        ttk.Radiobutton(
            m_top, text='Efter skatt', variable=self.monthly_tax_var,
            value='after', command=self._render_monthly_income,
        ).pack(side='left')
        ttk.Radiobutton(
            m_top, text='Före skatt', variable=self.monthly_tax_var,
            value='before', command=self._render_monthly_income,
        ).pack(side='left', padx=(6, 0))
        self.monthly_fig = Figure(figsize=(9, 5), dpi=100)
        self.monthly_ax = self.monthly_fig.add_subplot(111)
        self.monthly_canvas = FigureCanvasTkAgg(self.monthly_fig, master=monthly_tab)
        self.monthly_canvas.get_tk_widget().pack(fill='both', expand=True)
        self.monthly_canvas.mpl_connect(
            'motion_notify_event', self._on_monthly_hover,
        )
        self.monthly_canvas.mpl_connect(
            'axes_leave_event', self._on_monthly_leave,
        )
        self.monthly_canvas.mpl_connect(
            'figure_leave_event', self._on_monthly_leave,
        )
        self.monthly_pos_label = ttk.Label(
            monthly_tab, text='', anchor='w',
            font=('TkDefaultFont', 9), foreground='#555',
        )
        self.monthly_pos_label.pack(fill='x', pady=(2, 0))
        # State för monthly-grafen (fylls i _render_monthly_income)
        self._monthly_lines = []
        self._monthly_line_meta = []
        self._monthly_hover_line = None
        self._monthly_hover_text = None

        # Flik 3: Försäkringar (matris: rader = försäkring, kolumner = plan)
        self.ins_tab = ttk.Frame(self.right_notebook)
        self.right_notebook.add(self.ins_tab, text='Försäkringar')

        # Flik 3: Rankning — sortera valda planer efter kvar-mått
        self.rank_tab = ttk.Frame(self.right_notebook)
        self.right_notebook.add(self.rank_tab, text='Rankning')

        # Flik: Brytpunkt & vård — när planer går om varandra + vårdbuffert
        self.analysis_tab = ttk.Frame(self.right_notebook)
        self.right_notebook.add(self.analysis_tab, text='Brytpunkt & vård')
        self._build_analysis_tab()

        # Flik 4: Mix (EXPERIMENTELL) — mixa försäkrings-uttag från valda planer
        self.mix_tab = ttk.Frame(self.right_notebook)
        self.right_notebook.add(self.mix_tab, text='⚗ Mix (experimentell)')
        # Varningsbanner överst
        warn = tk.Frame(self.mix_tab, bg='#fff3cd')
        warn.pack(fill='x')
        tk.Label(
            warn,
            text='⚠  EXPERIMENTELL FUNKTION  —  '
                 'Resultatet är en beräkningsmodell baserad på riktiga månadsbelopp '
                 'från valda planer. Skatten approximeras från en av planerna '
                 '(korrekt inom samma start-familj men verifiera stora skillnader mot minpension.se).',
            bg='#fff3cd', fg='#7a5900',
            font=('TkDefaultFont', 9, 'bold'),
            wraplength=900, justify='left', padx=8, pady=6,
        ).pack(fill='x')
        # Kontroller
        mctrl = ttk.Frame(self.mix_tab, padding=(8, 8, 8, 4))
        mctrl.pack(fill='x')
        ttk.Label(
            mctrl, text='Bara planer med samma start kan mixas.',
            font=('TkDefaultFont', 9), foreground='#666',
        ).grid(row=0, column=0, columnspan=6, sticky='w', pady=(0, 4))
        ttk.Label(
            mctrl, text='Start-familj:', font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=1, column=0, sticky='w', padx=(0, 6))
        self.mix_family_var = tk.StringVar(value='')
        self.mix_family_combo = ttk.Combobox(
            mctrl, textvariable=self.mix_family_var, state='readonly', width=20,
        )
        self.mix_family_combo.grid(row=1, column=1, sticky='w')
        self.mix_family_combo.bind(
            '<<ComboboxSelected>>', lambda e: self._rebuild_mix_family_info(),
        )
        ttk.Label(
            mctrl, text='Kvar-strategi:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=1, column=2, sticky='w', padx=(16, 6))
        # Gemensam med Rankning-fliken (via self.compare_kvar_var) — sparas
        # i state-filen så inställningen kommer ihåg mellan sessioner
        self.mix_kvar_var = self.compare_kvar_var
        self.mix_kvar_var.trace_add(
            'write', lambda *_: self._mix_mark_stale(),
        )
        for i, lbl in enumerate(KVAR_LABELS):
            ttk.Radiobutton(
                mctrl, text=lbl, variable=self.mix_kvar_var, value=i,
            ).grid(row=1, column=3 + i, sticky='w', padx=4)
        # Slutår-kontroll: begränsa metrikerna till året <= detta.
        # Fylls med giltigt intervall när en familj väljs.
        ttk.Label(
            mctrl, text='Slutår för jämförelse:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=2, column=0, sticky='w', pady=(6, 0))
        # Gemensam med Rankning-fliken (via self.compare_end_year_var)
        self.mix_end_year_var = self.compare_end_year_var
        self.mix_end_year_spin = ttk.Spinbox(
            mctrl, textvariable=self.mix_end_year_var,
            from_=2020, to=2100, width=8,
            command=self._on_mix_end_year_change,
        )
        self.mix_end_year_spin.grid(
            row=2, column=1, sticky='w', pady=(6, 0), padx=(6, 0),
        )
        self.mix_end_year_spin.bind(
            '<Return>', lambda e: self._on_mix_end_year_change(),
        )
        self.mix_end_year_spin.bind(
            '<FocusOut>', lambda e: self._on_mix_end_year_change(),
        )
        self.mix_end_year_hint = ttk.Label(
            mctrl, text='', font=('TkDefaultFont', 9), foreground='#666',
        )
        self.mix_end_year_hint.grid(
            row=2, column=2, columnspan=4, sticky='w', padx=(8, 0), pady=(6, 0),
        )

        self.mix_run_btn = ttk.Button(
            mctrl, text='Räkna mix', command=self._run_mix,
        )
        self.mix_run_btn.grid(row=3, column=0, sticky='w', pady=(6, 0))
        self.mix_status = ttk.Label(
            mctrl, text='', font=('TkDefaultFont', 9), foreground='#555',
        )
        self.mix_status.grid(
            row=3, column=1, columnspan=5, sticky='w', padx=(8, 0), pady=(6, 0),
        )
        # Body för info + resultat
        self.mix_body = ttk.Frame(self.mix_tab)
        self.mix_body.pack(fill='both', expand=True, padx=8, pady=4)

        # Föreslå plan har flyttats till eget fönster (Verktyg → Föreslå plan)

        # Kontroller överst
        # Gemensam med Mix-fliken (via self.compare_kvar_var)
        self.rank_kvar_var = self.compare_kvar_var
        self.rank_metric_var = tk.StringVar(value='slutvarde')
        ctrl = ttk.Frame(self.rank_tab, padding=(8, 8, 8, 4))
        ctrl.pack(fill='x')
        ttk.Label(
            ctrl, text='Kvar-strategi:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=0, column=0, sticky='w', padx=(0, 6))
        for i, lbl in enumerate(KVAR_LABELS):
            ttk.Radiobutton(
                ctrl, text=lbl, variable=self.rank_kvar_var, value=i,
                command=self._rebuild_ranking,
            ).grid(row=0, column=1 + i, sticky='w', padx=4)
        ttk.Label(
            ctrl, text='Sortera på:', font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=1, column=0, sticky='w', padx=(0, 6), pady=(6, 0))
        metrics = [
            ('slutvarde', 'Slutvärde (sista året)'),
            ('lagsta', 'Lägsta värde (över hela perioden)'),
            ('total', 'Total (summan över alla år)'),
        ]
        for i, (val, lbl) in enumerate(metrics):
            ttk.Radiobutton(
                ctrl, text=lbl, variable=self.rank_metric_var, value=val,
                command=self._rebuild_ranking,
            ).grid(row=1, column=1 + i, sticky='w', padx=4, pady=(6, 0))
        # Slutår-kontroll — begränsar metrikerna till året <= detta
        ttk.Label(
            ctrl, text='Slutår för jämförelse:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=2, column=0, sticky='w', pady=(6, 0))
        # Gemensam med Mix-fliken (via self.compare_end_year_var) — så
        # slutåret synkas mellan Rankning och Mix och sparas i state
        self.rank_end_year_var = self.compare_end_year_var
        self.rank_end_year_spin = ttk.Spinbox(
            ctrl, textvariable=self.rank_end_year_var,
            from_=2020, to=2100, width=8,
            command=self._rebuild_ranking,
        )
        self.rank_end_year_spin.grid(
            row=2, column=1, sticky='w', pady=(6, 0), padx=(6, 0),
        )
        self.rank_end_year_spin.bind(
            '<Return>', lambda e: self._rebuild_ranking(),
        )
        self.rank_end_year_spin.bind(
            '<FocusOut>', lambda e: self._rebuild_ranking(),
        )
        self.rank_end_year_hint = ttk.Label(
            ctrl, text='', font=('TkDefaultFont', 9), foreground='#666',
        )
        self.rank_end_year_hint.grid(
            row=2, column=2, columnspan=4, sticky='w', padx=(8, 0), pady=(6, 0),
        )
        self._rank_min_year = 2020
        self._rank_max_year = 2100
        # Container för själva tabellen (byggs om i _rebuild_ranking)
        self.rank_body = ttk.Frame(self.rank_tab)
        self.rank_body.pack(fill='both', expand=True, padx=8, pady=4)

    def _on_selection_change(self):
        self._save_state()
        self._sync_preset_combo_to_selection()
        self._redraw()
        self._render_monthly_income()
        self._rebuild_insurance_matrix()
        self._rebuild_ranking()
        self._rebuild_mix_families()

    def _rebuild_mix_families(self):
        """Fyll dropdown med start-familjer bland valda planer.
        En 'familj' = alla planer med samma earliest_start."""
        if not hasattr(self, 'mix_family_combo'):
            return
        families = {}  # start-str → antal planer
        for name, var in self.plan_vars.items():
            if not var.get():
                continue
            tab = next(
                (t for t in self.app.tabs
                 if t.parsed and t.parsed.plan_name == name),
                None,
            )
            if tab is None or not tab.parsed.earliest_start:
                continue
            y, m = tab.parsed.earliest_start
            key = f'{y}-{m:02d}'
            families[key] = families.get(key, 0) + 1
        # Bara familjer med >= 2 planer — inget att mixa annars
        available = [
            f'{k}  ({n} planer)' for k, n in sorted(families.items()) if n >= 2
        ]
        self.mix_family_combo['values'] = available
        current = self.mix_family_var.get().split('  ')[0]
        if current and any(v.startswith(current + '  ') for v in available):
            for v in available:
                if v.startswith(current + '  '):
                    self.mix_family_var.set(v)
                    break
        elif available:
            self.mix_family_var.set(available[0])
        else:
            self.mix_family_var.set('')
        self._rebuild_mix_family_info()

    def _rebuild_mix_family_info(self):
        for w in self.mix_body.winfo_children():
            w.destroy()
        fam = self.mix_family_var.get()
        if not fam:
            ttk.Label(
                self.mix_body,
                text=(
                    'Ingen start-familj tillgänglig. Välj minst 2 planer med '
                    'samma uttagsstart i vänstra panelen.'
                ),
                foreground='#666',
            ).pack(pady=20)
            return
        family_key = fam.split('  ')[0]
        # Hitta planer i familjen
        family_tabs = self._family_tabs(family_key)
        if len(family_tabs) < 2:
            ttk.Label(
                self.mix_body, text='Behöver minst 2 planer.', foreground='#666',
            ).pack(pady=20)
            return

        # Räkna hur många försäkringar som varierar → antalet kombinationer
        varying, identical = self._classify_family_insurances(family_tabs)
        n_source = len(family_tabs)
        self._mix_current_varying = varying
        self._mix_current_n_source = n_source
        self._mix_current_family_tabs = family_tabs

        # Uppdatera Slutår-Spinboxens intervall utifrån familjens planer.
        # Default = sista året (samma som förut).
        min_year = None
        max_year = None
        for _, tab in family_tabs:
            if tab.calc and tab.calc.yearly:
                fy = tab.calc.yearly[0].year
                ly = tab.calc.yearly[-1].year
                if min_year is None or fy < min_year:
                    min_year = fy
                if max_year is None or ly > max_year:
                    max_year = ly
        if min_year is not None and max_year is not None:
            self._mix_min_year = min_year
            self._mix_max_year = max_year
            try:
                self.mix_end_year_spin.config(from_=min_year, to=max_year)
                # Sätt default (max_year) endast om ingen tidigare värde finns
                # (0) eller om värdet är utanför nya intervallet
                cur = self.mix_end_year_var.get()
                if cur == 0 or cur < min_year or cur > max_year:
                    self.mix_end_year_var.set(max_year)
                end_year_for_hint = self.mix_end_year_var.get()
                age_at_end = None
                for _, tab in family_tabs:
                    if not tab.calc or not tab.calc.yearly:
                        continue
                    for yy in tab.calc.yearly:
                        if yy.year == end_year_for_hint:
                            age_at_end = yy.age
                            break
                    if age_at_end is not None:
                        break
                if age_at_end is not None:
                    hint = (f'Välj slutår mellan {min_year} och {max_year}; '
                            f'ålder {age_at_end} år vid slutår '
                            f'{end_year_for_hint}')
                else:
                    hint = (f'Välj slutår mellan {min_year} och '
                            f'{max_year}')
                self.mix_end_year_hint.config(text=hint)
            except tk.TclError:
                pass

        # Nollställ source-vars per familj-byte
        self._mix_source_vars = {}
        for key in varying:
            self._mix_source_vars[key] = tk.StringVar(value='Mixa')

        info_lines = [
            f'Familj {family_key}: {n_source} planer.',
            f'Identiska försäkringar: {len(identical)}. '
            f'Varierande försäkringar: {len(varying)}.',
        ]
        ttk.Label(
            self.mix_body, text='\n'.join(info_lines),
            foreground='#333', justify='left',
        ).pack(anchor='w', pady=(4, 4))
        self._mix_combos_label = ttk.Label(
            self.mix_body, text='', foreground='#333',
        )
        self._mix_combos_label.pack(anchor='w', pady=(0, 8))
        if varying:
            ttk.Label(
                self.mix_body,
                text='Varierande försäkringar (välj "Mixa" eller lås till '
                     'en specifik plan — försäkringen ingår alltid i summan):',
                font=('TkDefaultFont', 9, 'bold'),
                wraplength=800, justify='left',
            ).pack(anchor='w')

            # Bygg dropdown-värden: 'Mixa' + "Lås till <plan-namn>" per plan
            dropdown_values = ['Mixa'] + [
                f'Lås till {pname}' for pname, _ in family_tabs
            ]
            combo_width = max(len(v) for v in dropdown_values) + 2

            grid_frame = ttk.Frame(self.mix_body)
            grid_frame.pack(anchor='w', fill='x', pady=(2, 0))
            for i, key in enumerate(varying):
                name, occ = key
                disp = name if occ == 0 else f'{name} #{occ + 1}'
                var = self._mix_source_vars[key]
                var.trace_add('write', lambda *_: self._mix_recount_combos())
                var.trace_add('write', lambda *_: self._mix_mark_stale())
                ttk.Label(
                    grid_frame, text=disp, foreground='#333',
                ).grid(row=i, column=0, sticky='w', padx=(4, 12))
                ttk.Combobox(
                    grid_frame, textvariable=var, values=dropdown_values,
                    state='readonly', width=combo_width,
                ).grid(row=i, column=1, sticky='w')
        self._mix_recount_combos()

    def _mix_mark_stale(self):
        """Markera att mix-resultatet är föråldrat — kräver ny körning.
        Kallas när sökrymden eller kvar-strategi ändras."""
        # Bara relevant om ett resultat visas — annars behöver vi inte varna
        if getattr(self, '_last_mix_results', None) is None:
            return
        self._mix_stale = True
        try:
            self.mix_status.config(
                text='⚠ Ändringar sedan senaste körning — klicka "Räkna mix" för att uppdatera',
                foreground='#c0392b',
            )
        except (AttributeError, tk.TclError):
            pass
        try:
            # Använd en accent-stil på knappen för att dra ögat
            self.mix_run_btn.config(style='Accent.TButton')
        except (AttributeError, tk.TclError):
            pass

    def _mix_clear_stale(self):
        """Ta bort stale-markeringen (efter lyckad körning)."""
        self._mix_stale = False
        try:
            self.mix_status.config(foreground='#555')
        except (AttributeError, tk.TclError):
            pass
        try:
            self.mix_run_btn.config(style='TButton')
        except (AttributeError, tk.TclError):
            pass

    def _mix_recount_combos(self):
        """Uppdatera 'Kombinationer att pröva'-labeln utifrån dropdown-val
        per varierande försäkring."""
        if not hasattr(self, '_mix_combos_label'):
            return
        try:
            self._mix_combos_label.winfo_exists()
        except tk.TclError:
            return
        n_source = getattr(self, '_mix_current_n_source', 1)
        varying = getattr(self, '_mix_current_varying', [])
        active = self._active_varying_keys(varying)
        n_active = len(active)
        n_combos = n_source ** n_active if n_active else 1
        text = (
            f'Kombinationer att pröva: {n_combos} '
            f'(mixar {n_active} av {len(varying)} varierande försäkringar).'
        )
        color = '#333'
        if n_combos > 10000:
            text += '  ⚠ många kombinationer'
            color = '#a06000'
        try:
            self._mix_combos_label.config(text=text, foreground=color)
        except tk.TclError:
            pass

    def _active_varying_keys(self, varying):
        """Returnera de varierande försäkringar som är i 'Mixa'-läge."""
        out = []
        for k in varying:
            var = self._mix_source_vars.get(k)
            if var is None or var.get() == 'Mixa':
                out.append(k)
        return out

    def _locked_varying_sources(self, varying):
        """Returnera dict {key: plan_idx} för varierande som är låsta till
        en specifik plan."""
        family_tabs = getattr(self, '_mix_current_family_tabs', [])
        name_to_idx = {pname: idx for idx, (pname, _) in enumerate(family_tabs)}
        out = {}
        for k in varying:
            var = self._mix_source_vars.get(k)
            if var is None:
                continue
            val = var.get()
            if val == 'Mixa':
                continue
            # Format: "Lås till <plan-namn>"
            if val.startswith('Lås till '):
                pname = val[len('Lås till '):]
                if pname in name_to_idx:
                    out[k] = name_to_idx[pname]
        return out

    def _family_tabs(self, family_key: str):
        """Returnera lista av (name, tab) för planer i vald familj, sorterade
        på plan-namn — så template-planen (index 0) alltid är samma oavsett
        i vilken ordning användaren markerar planerna. Utan detta kunde
        mix-resultaten skifta bara pga plan-ordning."""
        y_s, m_s = family_key.split('-')
        target = (int(y_s), int(m_s))
        out = []
        for name, var in self.plan_vars.items():
            if not var.get():
                continue
            tab = next(
                (t for t in self.app.tabs
                 if t.parsed and t.parsed.plan_name == name),
                None,
            )
            if tab is None or tab.parsed.earliest_start != target:
                continue
            out.append((name, tab))
        out.sort(key=lambda item: item[0])
        return out

    def _classify_family_insurances(self, family_tabs):
        """Dela upp försäkringar i identiska (samma i alla planer) vs varierande.
        Nyckel: (namn, förekomst-index inom planen).
        Returnerar (varying_keys, identical_keys)."""
        per_plan_map = {}  # plan_idx → {key: ins}
        for pi, (_, tab) in enumerate(family_tabs):
            seen = {}
            m = {}
            for ins in tab.parsed.insurances:
                k = seen.get(ins.name, 0)
                seen[ins.name] = k + 1
                m[(ins.name, k)] = ins
            per_plan_map[pi] = m

        all_keys = set()
        for m in per_plan_map.values():
            all_keys.update(m.keys())

        def _sig(ins):
            # Bara start + duration räknas för att avgöra om en försäkring
            # varierar mellan planer. Belopp-skillnader mellan planer med
            # samma uttags-konfiguration är oftast bara minpension.se's
            # avrundningar och skapar en meningslös sökrymds-explosion.
            if ins is None:
                return None
            return (ins.start, ins.duration)

        varying, identical = [], []
        for key in sorted(all_keys):
            sigs = {_sig(per_plan_map[pi].get(key)) for pi in per_plan_map}
            if len(sigs) == 1:
                identical.append(key)
            else:
                varying.append(key)
        return varying, identical

    def _run_mix(self):
        """Kör mix-optimering på vald start-familj — chunked med progress."""
        fam = self.mix_family_var.get()
        if not fam:
            return
        family_key = fam.split('  ')[0]
        family_tabs = self._family_tabs(family_key)
        if len(family_tabs) < 2:
            return

        varying_all, identical = self._classify_family_insurances(family_tabs)
        # Filtrera till bara de varierande försäkringar användaren markerat
        # för mix. Låsta varierande ingår ändå i summeringen via base med
        # den valda plan-källan (default plan 0).
        varying = self._active_varying_keys(varying_all)
        locked_source = self._locked_varying_sources(varying_all)
        n_source = len(family_tabs)
        n_combos = n_source ** len(varying) if varying else 1
        if n_combos == 0:
            return
        if n_combos > 50000:
            if not messagebox.askyesno(
                'Många kombinationer',
                f'{n_combos} kombinationer kan ta lång tid. Fortsätta?',
                parent=self.top,
            ):
                return

        # Setup: progressbar + avbryt-knapp ersätter Räkna mix-knappen under körning
        self._mix_gen = getattr(self, '_mix_gen', 0) + 1
        my_gen = self._mix_gen
        self.mix_run_btn.config(state='disabled')
        self._mix_clear_stale()  # rensa varning — vi räknar nu
        # Stäng ev. öppen fördelnings-popup — nya körningen ger nya iid:n så
        # popupen skulle bli föräldralös (kan inte destroyas via hover-flödet)
        self._destroy_mix_hover_tip()
        self._mix_hover_row = None
        self.mix_status.config(text=f'Räknar 0 av {n_combos} kombinationer…')

        # Skapa progress + avbryt-widgets (rensa gamla först)
        if hasattr(self, '_mix_progress'):
            try:
                self._mix_progress.destroy()
            except tk.TclError:
                pass
        if hasattr(self, '_mix_cancel_btn'):
            try:
                self._mix_cancel_btn.destroy()
            except tk.TclError:
                pass
        self._mix_progress = ttk.Progressbar(
            self.mix_status.master, mode='determinate',
            maximum=n_combos, value=0, length=200,
        )
        self._mix_progress.grid(row=4, column=0, sticky='w', pady=(4, 0))
        self._mix_cancel_btn = ttk.Button(
            self.mix_status.master, text='Avbryt',
            command=self._cancel_mix,
        )
        self._mix_cancel_btn.grid(
            row=4, column=1, sticky='w', pady=(4, 0), padx=(8, 0),
        )
        self.top.update_idletasks()

        # Förbered gemensam beräknings-state
        state = self._prepare_mix_state(family_tabs, varying, locked_source)
        state['gen'] = my_gen
        state['family_tabs'] = family_tabs
        state['varying'] = varying
        state['n_combos'] = n_combos
        state['results'] = []
        state['idx'] = 0

        # Kör chunkat via after()
        self.top.after(0, lambda: self._mix_step(state))

    def _on_compare_kvar_change(self):
        """Trace-callback för gemensam kvar-strategi: spara i state + re-render."""
        try:
            state = self.app._read_state()
            state['compare_kvar_strategy'] = int(self.compare_kvar_var.get())
            import json as _json
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                _json.dump(state, f, indent=2, ensure_ascii=False)
        except (ValueError, tk.TclError, OSError):
            pass
        try:
            self._rebuild_ranking()
        except (AttributeError, tk.TclError):
            pass

    def _on_compare_end_year_change(self):
        """Trace-callback för gemensam slutårs-variabel: uppdatera båda
        flikarna och spara i state-filen."""
        # Uppdatera state-filen (global inställning)
        try:
            state = self.app._read_state()
            state['compare_end_year'] = int(self.compare_end_year_var.get())
            import json as _json
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                _json.dump(state, f, indent=2, ensure_ascii=False)
        except (ValueError, tk.TclError, OSError):
            pass
        # Re-render båda flikarna (spinboxen som ändrats har egen
        # command-callback som täcker en av dem, men trace körs efter
        # spinbox-command så vi säkerställer båda uppdateras)
        try:
            self._rebuild_ranking()
        except (AttributeError, tk.TclError):
            pass
        try:
            self._on_mix_end_year_change()
        except (AttributeError, tk.TclError):
            pass

    def _on_mix_end_year_change(self):
        """Slutår ändrades — rendera om resultaten (utan att räkna om mixen)
        och uppdatera hint-texten med ålder vid slutåret."""
        try:
            self._mix_end_year_var_clamp()
        except tk.TclError:
            return
        # Uppdatera hint även utan resultat (t.ex. innan mixen körts)
        try:
            end_year = int(self.mix_end_year_var.get())
            min_y = getattr(self, '_mix_min_year', end_year)
            max_y = getattr(self, '_mix_max_year', end_year)
            age_at_end = None
            fam_tabs = getattr(self, '_mix_current_family_tabs', []) or []
            for _, tab in fam_tabs:
                if not tab.calc or not tab.calc.yearly:
                    continue
                for yy in tab.calc.yearly:
                    if yy.year == end_year:
                        age_at_end = yy.age
                        break
                if age_at_end is not None:
                    break
            if age_at_end is not None:
                hint = (f'Välj slutår mellan {min_y} och {max_y}; '
                        f'ålder {age_at_end} år vid slutår {end_year}')
            else:
                hint = f'Välj slutår mellan {min_y} och {max_y}'
            self.mix_end_year_hint.config(text=hint)
        except (ValueError, tk.TclError, AttributeError):
            pass
        # Re-rendera resultat-tabellen om vi har resultat att visa
        if getattr(self, '_last_mix_results', None) is None:
            return
        self._show_mix_results(
            self._last_mix_results,
            self._last_mix_family_tabs,
            self._last_mix_varying_keys,
        )

    def _mix_end_year_var_clamp(self):
        """Kläm slutår-värdet inom giltigt intervall."""
        min_y = getattr(self, '_mix_min_year', 2020)
        max_y = getattr(self, '_mix_max_year', 2100)
        try:
            y = int(self.mix_end_year_var.get())
        except (ValueError, tk.TclError):
            self.mix_end_year_var.set(max_y)
            return
        clamped = max(min_y, min(max_y, y))
        if clamped != y:
            self.mix_end_year_var.set(clamped)

    def _mix_metrics_at(self, vals, years, end_year):
        """Räkna slutvärde/lägsta/summa fram t.o.m. end_year.
        Returnerar dict eller None om ingen data <= end_year."""
        idx_end = None
        for i, y in enumerate(years):
            if y <= end_year:
                idx_end = i
            else:
                break
        if idx_end is None:
            return None
        v = vals[:idx_end + 1]
        y = years[:idx_end + 1]
        i_min = min(range(len(v)), key=lambda k: v[k])
        return {
            'slutvarde': v[-1],
            'slut_year': y[-1],
            'lagsta': v[i_min],
            'lagsta_ar': y[i_min],
            'total': sum(v),
        }

    def _render_mix_self_test(self, family_tabs, end_year):
        """Kör mix-approximationen mot varje riktig plan i familjen och
        jämför slutvärden. Visar diff i mix_body så användaren ser
        approximationens felmarginal."""
        if not family_tabs:
            return
        brackets = self.app.get_brackets() or []
        sparande = self.app.get_sparande() or 0.0
        growth_pct = self.app.get_growth_pct() or 0.0
        growth_mode = self.app.get_growth_mode()
        kvar_idx = self.mix_kvar_var.get()
        attr = ('kvar_1', 'kvar_2', 'kvar_3')[kvar_idx]

        # Template = första planen (samma val som mix-motorn använder)
        template_parsed = family_tabs[0][1].parsed

        # Bygg per-plan-map på samma sätt som _run_mix
        per_plan_map = []
        for _, tab in family_tabs:
            seen = {}
            m = {}
            for ins in tab.parsed.insurances:
                k = seen.get(ins.name, 0)
                seen[ins.name] = k + 1
                m[(ins.name, k)] = ins
            per_plan_map.append(m)

        rows = []
        diffs_pct = []
        for pi, (pname, tab) in enumerate(family_tabs):
            if not tab.calc or not tab.calc.yearly:
                continue
            # Verkligt slutvärde för denna plan vid end_year
            real_vals = [getattr(y, attr) for y in tab.calc.yearly]
            real_years = [y.year for y in tab.calc.yearly]
            real_m = self._mix_metrics_at(real_vals, real_years, end_year)
            if real_m is None:
                continue
            real_end = real_m['slutvarde']

            # Bygg mix-config där varje försäkring tas från denna plan
            chosen = {}
            for key, ins in per_plan_map[pi].items():
                chosen[key] = (pi, ins)
            try:
                synth = self._synthesize_mix_plan(
                    chosen, family_tabs, template_parsed,
                )
                calc = calculate_plan(
                    synth, sparande, brackets, None,
                    growth_pct, growth_mode,
                )
            except Exception:
                continue
            if not calc.yearly:
                continue
            mix_vals = [getattr(y, attr) for y in calc.yearly]
            mix_years = [y.year for y in calc.yearly]
            mix_m = self._mix_metrics_at(mix_vals, mix_years, end_year)
            if mix_m is None:
                continue
            mix_end = mix_m['slutvarde']
            diff = mix_end - real_end
            base = abs(real_end) if abs(real_end) > 1e-6 else 1.0
            diff_pct = 100.0 * diff / base
            rows.append((pname, real_end, mix_end, diff, diff_pct))
            diffs_pct.append(diff_pct)

        if not rows:
            return

        # Bygg text-blurb med monospace-font
        max_name = min(35, max(len(r[0]) for r in rows))
        lines = []
        lines.append(
            'Approximationens kvalitet (self-test) — varje plan mixad med '
            'sina EGNA configs bör ge samma slutvärde som originalet:'
        )
        header = (
            f'  {"Plan":<{max_name}} '
            f'{"Verkligt":>13} '
            f'{"Mix-approx":>13} '
            f'{"Diff":>13} '
            f'{"%":>7}'
        )
        lines.append(header)
        lines.append('  ' + '-' * (max_name + 3 + 13 + 1 + 13 + 1 + 13 + 1 + 7))
        for pname, real_end, mix_end, diff, diff_pct in rows:
            name_show = pname if len(pname) <= max_name else pname[:max_name - 1] + '…'
            diff_str = f'{diff:+,.0f}'.replace(',', '\xa0')
            lines.append(
                f'  {name_show:<{max_name}} '
                f'{fmt_kr(real_end):>13} '
                f'{fmt_kr(mix_end):>13} '
                f'{diff_str:>13} '
                f'{diff_pct:>+6.1f}%'
            )
        # Sammanfattning
        abs_diffs = [abs(d) for d in diffs_pct]
        mean_abs = sum(abs_diffs) / len(abs_diffs)
        max_abs = max(abs_diffs)
        lines.append('')
        lines.append(
            f'  Medelfel: ±{mean_abs:.1f}%   '
            f'Max fel: ±{max_abs:.1f}%   '
            f'(tolka mix-slutvärden med denna felmarginal)'
        )

        # Färg baserat på max-fel: <2% grön, <5% gul, annars röd
        if max_abs < 2:
            fg = '#0a6b0a'
        elif max_abs < 5:
            fg = '#8a6a00'
        else:
            fg = '#a00'

        lbl = tk.Label(
            self.mix_body,
            text='\n'.join(lines),
            font=('Consolas', 9),
            justify='left',
            anchor='w',
            fg=fg,
            bg='#f8f8f8',
            relief='solid',
            borderwidth=1,
            padx=6,
            pady=4,
        )
        lbl._mix_result = True
        lbl.pack(anchor='w', fill='x', pady=(0, 6))

    def _cancel_mix(self):
        """Bryt pågående mix-körning genom att invalidera gen-räknaren."""
        self._mix_gen = getattr(self, '_mix_gen', 0) + 1
        self.mix_status.config(text='Avbruten.')
        self._finish_mix_ui()

    def _finish_mix_ui(self):
        """Städa upp progressbar/avbryt-widgets när körning slutförs eller avbryts."""
        self.mix_run_btn.config(state='normal')
        if hasattr(self, '_mix_progress'):
            try:
                self._mix_progress.destroy()
            except tk.TclError:
                pass
        if hasattr(self, '_mix_cancel_btn'):
            try:
                self._mix_cancel_btn.destroy()
            except tk.TclError:
                pass

    def _prepare_mix_state(self, family_tabs, varying_keys, locked_source=None):
        """Bygg per-plan-mappar och choice_space en gång så step-funktionen kan
        återanvända dem utan att göra om jobbet varje varv. locked_source =
        dict {key: plan_idx} för varierande försäkringar som ska låsas till
        en specifik plan istället för att mixas."""
        import itertools
        locked_source = locked_source or {}
        template_name, template_tab = family_tabs[0]
        template_parsed = template_tab.parsed
        per_plan_map = []
        for _, tab in family_tabs:
            seen = {}
            m = {}
            for ins in tab.parsed.insurances:
                k = seen.get(ins.name, 0)
                seen[ins.name] = k + 1
                m[(ins.name, k)] = ins
            per_plan_map.append(m)
        base_ins_by_key = {}
        for k in per_plan_map[0].keys():
            if k in varying_keys:
                continue
            # Låst varierande: hämta från specificerad plan (fallback plan 0)
            src_idx = locked_source.get(k, 0)
            if k in per_plan_map[src_idx]:
                base_ins_by_key[k] = (src_idx, per_plan_map[src_idx][k])
            else:
                base_ins_by_key[k] = (0, per_plan_map[0][k])
        brackets = self.app.get_brackets() or []
        sparande = self.app.get_sparande() or 0.0
        growth_pct = self.app.get_growth_pct() or 0.0
        growth_mode = self.app.get_growth_mode()
        choice_space = list(itertools.product(
            range(len(family_tabs)), repeat=len(varying_keys),
        ))
        return {
            'template_parsed': template_parsed,
            'per_plan_map': per_plan_map,
            'base_ins_by_key': base_ins_by_key,
            'brackets': brackets,
            'sparande': sparande,
            'growth_pct': growth_pct,
            'growth_mode': growth_mode,
            'choice_space': choice_space,
        }

    def _mix_step(self, state):
        """Kör en batch av kombinationer, uppdatera progress, schemalägg nästa."""
        # Avbruten? (någon inkrementerade _mix_gen efter denna körning startades)
        if state['gen'] != self._mix_gen:
            return
        CHUNK = 100
        varying = state['varying']
        per_plan_map = state['per_plan_map']
        base = state['base_ins_by_key']
        family_tabs = state['family_tabs']
        template_parsed = state['template_parsed']
        choice_space = state['choice_space']
        results = state['results']
        n_combos = state['n_combos']
        kvar_idx = self.mix_kvar_var.get()
        attr = ('kvar_1', 'kvar_2', 'kvar_3')[kvar_idx]

        end = min(state['idx'] + CHUNK, len(choice_space))
        try:
            for i in range(state['idx'], end):
                choices = choice_space[i]
                chosen = dict(base)
                skip = False
                for var_i, plan_idx in enumerate(choices):
                    key = varying[var_i]
                    if key not in per_plan_map[plan_idx]:
                        skip = True
                        break
                    chosen[key] = (plan_idx, per_plan_map[plan_idx][key])
                if skip:
                    continue
                synth = self._synthesize_mix_plan(
                    chosen, family_tabs, template_parsed,
                )
                calc = calculate_plan(
                    synth, state['sparande'], state['brackets'], None,
                    state['growth_pct'], state['growth_mode'],
                )
                if not calc.yearly:
                    continue
                vals = [getattr(y, attr) for y in calc.yearly]
                years = [y.year for y in calc.yearly]
                results.append({
                    'choices': choices,
                    'vals': vals,
                    'years': years,
                })
        except Exception as e:
            messagebox.showerror(
                'Mix-fel', f'Kunde inte räkna: {e}', parent=self.top,
            )
            self._mix_gen += 1  # invalidera
            self.mix_status.config(text='Fel — se dialog.')
            self._finish_mix_ui()
            return

        state['idx'] = end
        try:
            self._mix_progress.config(value=end)
        except (tk.TclError, AttributeError):
            pass
        pct = int(100 * end / n_combos) if n_combos else 100
        self.mix_status.config(
            text=f'Räknar {end} av {n_combos} kombinationer ({pct} %)…',
        )

        if end < len(choice_space):
            # Yield till event-loopen så avbryt-klick kan behandlas
            self.top.after(1, lambda: self._mix_step(state))
        else:
            # Klar
            self.mix_status.config(
                text=f'Klar — {len(results)} giltiga kombinationer.',
            )
            self._finish_mix_ui()
            self._show_mix_results(
                results, state['family_tabs'], state['varying'],
            )

    def _compute_all_mixes(self, family_tabs, varying_keys):
        """Enumeraera alla kombinationer och räkna kvar-metriker för varje.
        Använder första planen som template för skatte-satser och födelsedata."""
        import itertools

        template_name, template_tab = family_tabs[0]
        template_parsed = template_tab.parsed
        # Indexerade ins-listor per plan
        per_plan_map = []
        for _, tab in family_tabs:
            seen = {}
            m = {}
            for ins in tab.parsed.insurances:
                k = seen.get(ins.name, 0)
                seen[ins.name] = k + 1
                m[(ins.name, k)] = ins
            per_plan_map.append(m)
        # För icke-varierande försäkringar: använd template-planens (första)
        base_ins_by_key = {}
        for k in per_plan_map[0].keys():
            if k not in varying_keys:
                base_ins_by_key[k] = (0, per_plan_map[0][k])

        # Global brackets och sparande
        brackets = self.app.get_brackets() or []
        sparande = self.app.get_sparande() or 0.0
        growth_pct = self.app.get_growth_pct() or 0.0
        growth_mode = self.app.get_growth_mode()

        results = []
        # Enumeraera alla val: varje varierande försäkring kan komma från vilken som helst av N planer
        choice_space = list(itertools.product(
            range(len(family_tabs)), repeat=len(varying_keys),
        ))

        for choices in choice_space:
            # Bygg chosen_ins_by_key
            chosen = dict(base_ins_by_key)
            for var_i, plan_idx in enumerate(choices):
                key = varying_keys[var_i]
                if key not in per_plan_map[plan_idx]:
                    # Nyckeln saknas i den valda planen — hoppa denna kombination
                    chosen = None
                    break
                chosen[key] = (plan_idx, per_plan_map[plan_idx][key])
            if chosen is None:
                continue

            # Syntetisera ParsedPlan
            synth = self._synthesize_mix_plan(
                chosen, family_tabs, template_parsed,
            )
            calc = calculate_plan(
                synth, sparande, brackets, None, growth_pct, growth_mode,
            )
            if not calc.yearly:
                continue
            kvar_idx = self.mix_kvar_var.get()
            attr = ('kvar_1', 'kvar_2', 'kvar_3')[kvar_idx]
            vals = [getattr(y, attr) for y in calc.yearly]
            years = [y.year for y in calc.yearly]
            i_min = min(range(len(vals)), key=lambda i: vals[i])
            results.append({
                'choices': choices,
                'slutvarde': vals[-1],
                'lagsta': vals[i_min],
                'lagsta_ar': years[i_min],
                'total': sum(vals),
            })
        return results

    def _synthesize_mix_plan(self, chosen_ins_by_key, family_tabs, template_parsed):
        """Bygg en syntetisk ParsedPlan från valda försäkringar.
        Breakpoints = union av datum från alla involverade källplaner.
        Före-skatt = sum av amounts vid varje datum. Efter-skatt = template-planens
        skattefaktor tillämpad på totalen."""
        # Samla alla brytpunkts-datum
        all_dates = set()
        for _, tab in family_tabs:
            for bp in tab.parsed.breakpoints:
                all_dates.add(bp.date)
        all_dates = sorted(all_dates)

        # Backward-fill skattesats från template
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

        def _amount_from_source(ins, source_tab, date):
            """Amount from `ins` at `date` given its source plan's breakpoints."""
            if not ins.amounts_before_tax:
                return 0
            bps = source_tab.parsed.breakpoints
            idx = None
            for i, bp in enumerate(bps):
                if bp.date <= date:
                    idx = i
                else:
                    break
            if idx is None or idx >= len(ins.amounts_before_tax):
                return 0
            return ins.amounts_before_tax[idx] or 0

        def _tax_rate_at(date):
            idx = None
            for i, bp in enumerate(tmpl_bps):
                if bp.date <= date:
                    idx = i
                else:
                    break
            if idx is None:
                return None
            return tmpl_rates[idx]

        # Bygg breakpoints
        new_bps = []
        for d in all_dates:
            total_before = 0
            for key, (plan_idx, ins) in chosen_ins_by_key.items():
                _, source_tab = family_tabs[plan_idx]
                total_before += _amount_from_source(ins, source_tab, d)
            rate = _tax_rate_at(d)
            if rate is not None and total_before > 0:
                total_after = round(total_before * (1 - rate))
            else:
                total_after = None
            new_bps.append(Breakpoint(
                date=d, before_tax=int(total_before), after_tax=total_after,
            ))

        # Insurances: kopior med korrekta amounts per nya bp-datum
        new_ins = []
        for key, (plan_idx, ins) in chosen_ins_by_key.items():
            _, source_tab = family_tabs[plan_idx]
            new_amounts = [
                _amount_from_source(ins, source_tab, d) or 0
                for d in all_dates
            ]
            new_ins.append(Insurance(
                name=ins.name, start=ins.start, duration=ins.duration,
                amounts_before_tax=new_amounts,
            ))

        return ParsedPlan(
            plan_name=f'MIX ({template_parsed.plan_name})',
            insurances=new_ins,
            breakpoints=new_bps,
            birth_year=template_parsed.birth_year,
            birth_month=template_parsed.birth_month,
            earliest_start=template_parsed.earliest_start,
        )

    def _on_mix_row_hover(self, event):
        """Visa popup-fönster med hela fördelningen för raden."""
        tree = getattr(self, '_mix_tree', None)
        if tree is None:
            return
        row_id = tree.identify_row(event.y)
        if not row_id:
            self._on_mix_row_leave(event)
            return
        if row_id == getattr(self, '_mix_hover_row', None):
            return
        info = self._mix_row_info.get(row_id)
        if not info:
            return
        self._mix_hover_row = row_id
        try:
            self._render_mix_detail(info, event)
        except Exception:
            pass

    def _build_mix_detail_text(self, info):
        """Bygg fördelnings-text för given rad-info. Returnerar None vid fel."""
        family_tabs = self._mix_family_tabs_for_hover
        per_plan_map = self._mix_per_plan_map_disp
        varying_keys = self._mix_varying_keys_for_hover

        ins_with_source = []
        if info['kind'] == 'ref':
            pi = info['plan_idx']
            for ins in family_tabs[pi][1].parsed.insurances:
                ins_with_source.append((ins, family_tabs[pi][0]))
        else:
            choices = info['choices']
            var_source = {
                varying_keys[i]: pi for i, pi in enumerate(choices)
            }
            for key, ins in per_plan_map[0].items():
                pi = var_source.get(key, 0)
                if key in per_plan_map[pi]:
                    ins_with_source.append(
                        (per_plan_map[pi][key], family_tabs[pi][0]),
                    )
                else:
                    ins_with_source.append((ins, family_tabs[0][0]))

        def _fmt_ym(ym):
            return f'{ym[0]}-{ym[1]:02d}' if ym else '?'

        def _fmt_dur(dur):
            if dur is None:
                return 'Livet ut'
            y, m = dur
            if y and m:
                return f'{y} år {m} mån'
            if y:
                return f'{y} år'
            if m:
                return f'{m} mån'
            return '—'

        varying_names = {k[0] for k in varying_keys}
        # Inställnings-rad överst med kontext för beräkningen
        try:
            kvar_label = KVAR_LABELS[self.compare_kvar_var.get()]
        except (IndexError, tk.TclError, AttributeError):
            kvar_label = '?'
        try:
            set_num = self.app.active_set_var.get() + 1
        except (tk.TclError, AttributeError):
            set_num = '?'
        try:
            sparande = self.app.get_sparande() or 0
            sparande_s = f'{fmt_kr(sparande)} kr'
        except (AttributeError, TypeError):
            sparande_s = '?'
        try:
            growth = self.app.get_growth_pct() or 0
            if growth > 0:
                growth_s = f'{growth:g} %'.replace('.', ',')
            else:
                growth_s = 'ingen'
        except (AttributeError, TypeError):
            growth_s = '?'
        try:
            end_year = int(self.compare_end_year_var.get())
            # Hitta åldern vid slutåret (från första valda plans calc)
            age_at_end = None
            for _, tab in (family_tabs or []):
                if not tab.calc or not tab.calc.yearly:
                    continue
                for yy in tab.calc.yearly:
                    if yy.year == end_year:
                        age_at_end = yy.age
                        break
                if age_at_end is not None:
                    break
            if age_at_end is not None:
                end_year_s = f'{end_year} (ålder {age_at_end} år)'
            else:
                end_year_s = str(end_year)
        except (ValueError, tk.TclError, AttributeError):
            end_year_s = '?'

        # Räkna ut närmast originalplan tidigt så vi kan markera avvikare i
        # fördelnings-listan nedan
        closest_names = []
        closest_max_c = 0
        closest_total = 0
        closest_source_names = set()  # plan-namn som räknas som "närmast"
        if info.get('kind') == 'mix' and family_tabs:
            choices = info.get('choices') or ()
            counts = {}
            for pi in choices:
                counts[pi] = counts.get(pi, 0) + 1
            if counts:
                closest_max_c = max(counts.values())
                closest_idxs = [
                    pi for pi, c in counts.items() if c == closest_max_c
                ]
                closest_names = [family_tabs[pi][0] for pi in closest_idxs]
                closest_source_names = set(closest_names)
                closest_total = len(choices)

        lines = [
            'Inställningar:',
            f'  Kvar-strategi: {kvar_label}',
            f'  Utgiftsset: Set {set_num}',
            f'  Ursprungssparande: {sparande_s}',
            f'  Tillväxt: {growth_s}',
            f'  Slutår för jämförelse: {end_year_s}',
            '',
            f'Fördelning för {info["label"]}:',
            '',
        ]
        name_w = max((len(ins.name) for ins, _ in ins_with_source), default=20)
        for ins, src in ins_with_source:
            is_var = ins.name in varying_names
            # För mix-rader: markera varying-försäkringar där källan AVVIKER
            # från närmast originalplan med ⚠ istället för ●
            if is_var and closest_source_names and src not in closest_source_names:
                marker = '* '
            elif is_var:
                marker = '● '
            else:
                marker = '  '
            name_col = f'{ins.name:<{name_w}}'
            sd = f'{_fmt_ym(ins.start)} · {_fmt_dur(ins.duration)}'
            lines.append(f'{marker}{name_col}   {sd:<22}   {src}')
        # Metric-rad efter fördelningen
        m = info.get('metrics')
        if m:
            lines.append('')
            lines.append(
                f'Slutvärde: {fmt_kr(m["slutvarde"])} kr   '
                f'Lägsta: {fmt_kr(m["lagsta"])} kr   '
                f'År: {m["lagsta_ar"]}   '
                f'Summa: {fmt_kr(m["total"])} kr'
            )
        # Sammanfattning av närmast originalplan (efter markeringarna ovan)
        if closest_names:
            if len(closest_names) == 1:
                lines.append(
                    f'Närmast originalplan: {closest_names[0]} '
                    f'(matchar {closest_max_c} av {closest_total} mixade '
                    f'försäkringar; * = avviker)'
                )
            else:
                lines.append(
                    f'Närmast originalplaner (matchar {closest_max_c} av '
                    f'{closest_total}; * = avviker): '
                    + ', '.join(closest_names)
                )
        return '\n'.join(lines)

    def _render_mix_detail(self, info, event=None):
        """Visa fördelnings-popup för given rad-info."""
        text = self._build_mix_detail_text(info)
        if text is None:
            return
        # Destroya ev. tidigare popup och skapa ny nära muspekaren
        self._destroy_mix_hover_tip()
        tw = tk.Toplevel(self.top)
        tw.wm_overrideredirect(True)
        tk.Label(
            tw, text=text, justify='left', anchor='w',
            font=('Consolas', 9),
            background='#ffffe0', relief='solid', borderwidth=1,
            padx=8, pady=6,
        ).pack()
        if event is not None:
            x = event.x_root + 14
            y = event.y_root + 10
        else:
            x, y = 100, 100
        tw.wm_geometry(f'+{x}+{y}')
        try:
            tw.attributes('-topmost', True)
        except tk.TclError:
            pass
        tw.lift()
        self._mix_hover_tip = tw

    def _on_mix_row_leave(self, event=None):
        self._mix_hover_row = None
        self._destroy_mix_hover_tip()

    def _on_mix_row_right_click(self, event):
        """Högerklick på rad: kopiera fördelnings-texten till urklipp."""
        tree = getattr(self, '_mix_tree', None)
        if tree is None:
            return
        row_id = tree.identify_row(event.y)
        if not row_id:
            return
        info = self._mix_row_info.get(row_id)
        if not info:
            return
        text = self._build_mix_detail_text(info)
        if text is None:
            return
        try:
            self.top.clipboard_clear()
            self.top.clipboard_append(text)
            self.top.update()  # tvinga fram uppdatering till OS-clipboard
        except tk.TclError:
            return
        # Kort feedback: ändra popup-etiketten tillfälligt
        try:
            tw = self._mix_hover_tip
            if tw is not None:
                for child in tw.winfo_children():
                    if isinstance(child, tk.Label):
                        cur = child.cget('text')
                        child.config(
                            text='✓ Kopierat till urklipp!\n\n' + cur,
                        )
                        break
        except tk.TclError:
            pass


    def _destroy_mix_hover_tip(self):
        tw = getattr(self, '_mix_hover_tip', None)
        if tw is not None:
            try:
                tw.destroy()
            except tk.TclError:
                pass
            self._mix_hover_tip = None

    def _show_mix_results(self, results, family_tabs, varying_keys):
        """Rendera top-20 kombinationer sorterade på slutvärde vid valt slutår.
        Sparar också results/family_tabs/varying_keys så att slutår-ändring kan
        re-rendera utan ny kalkyl."""
        # Stäng ev. öppen fördelnings-popup — gammalt tree destrueras nedan
        # och popup:en skulle bli hängande utan tillhörande iid
        self._destroy_mix_hover_tip()
        self._mix_hover_row = None
        # Rensa gamla resultat under family-info
        for w in list(self.mix_body.winfo_children()):
            if getattr(w, '_mix_result', False):
                w.destroy()

        # Behåll för framtida slutår-re-render
        self._last_mix_results = results
        self._last_mix_family_tabs = family_tabs
        self._last_mix_varying_keys = varying_keys

        if not results:
            lbl = ttk.Label(
                self.mix_body, text='Inga giltiga kombinationer.',
                foreground='#a00',
            )
            lbl._mix_result = True
            lbl.pack(anchor='w', pady=(8, 0))
            return

        # Räkna metriker vid valt slutår
        try:
            end_year = int(self.mix_end_year_var.get())
        except (ValueError, tk.TclError):
            end_year = getattr(self, '_mix_max_year', 9999)

        # Uppdatera hint med ålder vid slutåret
        age_at_end = None
        for _, tab in family_tabs:
            if not tab.calc or not tab.calc.yearly:
                continue
            for yy in tab.calc.yearly:
                if yy.year == end_year:
                    age_at_end = yy.age
                    break
            if age_at_end is not None:
                break
        try:
            min_y = getattr(self, '_mix_min_year', end_year)
            max_y = getattr(self, '_mix_max_year', end_year)
            if age_at_end is not None:
                self.mix_end_year_hint.config(
                    text=f'Välj slutår mellan {min_y} och {max_y}; '
                         f'ålder {age_at_end} år vid slutår {end_year}',
                )
            else:
                self.mix_end_year_hint.config(
                    text=f'Välj slutår mellan {min_y} och {max_y}',
                )
        except (AttributeError, tk.TclError):
            pass

        computed = []
        for r in results:
            m = self._mix_metrics_at(r['vals'], r['years'], end_year)
            if m is None:
                continue
            computed.append({**r, **m})
        if not computed:
            lbl = ttk.Label(
                self.mix_body,
                text=f'Inga resultat med data t.o.m. år {end_year}.',
                foreground='#a00',
            )
            lbl._mix_result = True
            lbl.pack(anchor='w', pady=(8, 0))
            return

        computed.sort(key=lambda r: r['slutvarde'], reverse=True)
        # Dedup:a på slutvärde (avrundat till närmaste 100 kr för att fånga
        # avrundningsvariation). För varje unikt slutvärde behåll första
        # kombinationen som representant + räknare för hur många kombinationer
        # som gav samma nivå.
        grouped = []
        seen_key = None
        for r in computed:
            key = round(r['slutvarde'] / 100) * 100
            if grouped and grouped[-1]['_key'] == key:
                grouped[-1]['_count'] += 1
            else:
                grouped.append({**r, '_key': key, '_count': 1})
        top = grouped[:20]
        best = top[0]['slutvarde']

        header = ttk.Label(
            self.mix_body,
            text=(
                f'Slutår för jämförelse: {end_year}. '
                f'Först originalplanerna som referens, sen top {len(top)} '
                f'mix-kombinationer sorterade på kvar-värdet vid slutåret '
                f'(#1 = bäst).'
            ),
            font=('TkDefaultFont', 9, 'bold'),
        )
        header._mix_result = True
        header.pack(anchor='w', pady=(12, 4))

        # Self-test: hur bra approximeras hela planer av mix-modellen?
        # För varje riktig plan: bygg mix med den planens egna configs och
        # jämför mot planens verkliga slutvärde. Visar approximationens
        # felmarginal så användaren vet vad de kan lita på.
        try:
            self._render_mix_self_test(family_tabs, end_year)
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            try:
                with open('selftest_debug.log', 'a', encoding='utf-8') as f:
                    f.write(f'--- self-test call failed ---\n{tb}\n')
            except OSError:
                pass
            # Visa åtminstone en fel-etikett så användaren ser att något gick fel
            err_lbl = ttk.Label(
                self.mix_body,
                text=f'(Self-test misslyckades: {e})',
                foreground='#a00',
                font=('TkDefaultFont', 9, 'italic'),
            )
            err_lbl._mix_result = True
            err_lbl.pack(anchor='w', pady=(4, 0))

        # Tabell: # | Slut | Lägsta | År | Summa | Δ | Val per varierande försäkring
        cols = ['pos', 'slutvarde', 'count', 'lagsta', 'lagsta_ar', 'total', 'diff']
        for i, key in enumerate(varying_keys):
            cols.append(f'v{i}')
        headers = {
            'pos': '#', 'slutvarde': 'Slutvärde',
            'count': 'Antal',
            'lagsta': 'Lägsta', 'lagsta_ar': 'År',
            'total': 'Summa', 'diff': 'Δ #1',
        }
        for i, key in enumerate(varying_keys):
            name, occ = key
            disp = name if occ == 0 else f'{name} #{occ + 1}'
            # Trunkera för header
            if len(disp) > 22:
                disp = disp[:20] + '…'
            headers[f'v{i}'] = disp
        widths = {
            'pos': 140, 'slutvarde': 110, 'count': 55,
            'lagsta': 110, 'lagsta_ar': 55, 'total': 130, 'diff': 100,
        }
        for i in range(len(varying_keys)):
            widths[f'v{i}'] = 200

        container = ttk.Frame(self.mix_body)
        container._mix_result = True
        container.pack(fill='both', expand=True, pady=(0, 4))
        tree = ttk.Treeview(
            container, columns=cols, show='headings',
            height=min(len(top) + len(family_tabs) + 2, 18),
        )
        for c in cols:
            tree.heading(c, text=headers[c])
            anchor = 'center' if c == 'lagsta_ar' else (
                'e' if c in ('slutvarde', 'lagsta', 'total', 'diff') else 'w'
            )
            tree.column(c, width=widths[c], minwidth=widths[c], anchor=anchor, stretch=False)
        tree.tag_configure('best', background='#e0f0d0', font=('TkDefaultFont', 9, 'bold'))
        tree.tag_configure('row_a', background='#ffffff')
        tree.tag_configure('row_b', background='#f5f5f5')
        tree.tag_configure(
            'ref', background='#e6f0ff', font=('TkDefaultFont', 9, 'italic'),
        )

        vsb = ttk.Scrollbar(container, orient='vertical', command=tree.yview)
        hsb = ttk.Scrollbar(container, orient='horizontal', command=tree.xview)
        tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        tree.grid(row=0, column=0, sticky='nsew')
        vsb.grid(row=0, column=1, sticky='ns')
        hsb.grid(row=1, column=0, sticky='ew')
        container.rowconfigure(0, weight=1)
        container.columnconfigure(0, weight=1)

        # Fullständigt plan-namn för val-cellerna — inte bara "8 år"-suffixet.
        # Visa försäkringens faktiska uttagsstart och längd i val-cellerna,
        # inte källplanens namn — det är det som är intressant när man ska
        # skapa en ny plan på minpension.se.
        plan_labels = [pname for pname, _ in family_tabs]

        def _fmt_start_dur(ins):
            if ins is None:
                return '—'
            start = (f'{ins.start[0]}-{ins.start[1]:02d}'
                     if ins.start else '?')
            if ins.duration is None:
                dur = 'Livet ut'
            else:
                y, m = ins.duration
                if y and m:
                    dur = f'{y} år {m} mån'
                elif y:
                    dur = f'{y} år'
                elif m:
                    dur = f'{m} mån'
                else:
                    dur = '—'
            return f'{start} · {dur}'

        # Per-plan-map för att kunna slå upp ins → start/duration i val-celler
        per_plan_map_disp = []
        for _, tab in family_tabs:
            m = {(ins.name, 0): ins for ins in tab.parsed.insurances}
            per_plan_map_disp.append(m)

        # Hover-tooltip state: iid → {kind, choices/plan_idx, label}
        row_info = {}
        self._mix_row_info = row_info
        self._mix_per_plan_map_disp = per_plan_map_disp
        self._mix_varying_keys_for_hover = varying_keys
        self._mix_family_tabs_for_hover = family_tabs
        self._mix_hover_tip = None
        self._mix_hover_row = None

        # Referens-rader: originalplanerna utan mix, så användaren kan jämföra
        # mixens topp-rader mot dem direkt. Metrikerna klämmas mot samma slutår.
        kvar_idx = self.mix_kvar_var.get()
        kvar_attr = ('kvar_1', 'kvar_2', 'kvar_3')[kvar_idx]
        for pi, (pname, tab) in enumerate(family_tabs):
            if not tab.calc or not tab.calc.yearly:
                continue
            vals = [getattr(y, kvar_attr) for y in tab.calc.yearly]
            years = [y.year for y in tab.calc.yearly]
            m = self._mix_metrics_at(vals, years, end_year)
            if m is None:
                continue
            diff = m['slutvarde'] - best
            diff_s = f'{diff:+,.0f}'.replace(',', ' ') + ' kr'
            values = [
                pname,
                f'{fmt_kr(m["slutvarde"])} kr',
                '',  # Antal-kolumnen tom för referens-rader
                f'{fmt_kr(m["lagsta"])} kr',
                str(m['lagsta_ar']),
                f'{fmt_kr(m["total"])} kr',
                diff_s,
            ]
            # Val-cellerna: originalplanens start · längd för respektive försäkring
            for key in varying_keys:
                ins = per_plan_map_disp[pi].get(key)
                values.append(_fmt_start_dur(ins))
            iid = tree.insert('', 'end', values=values, tags=('ref',))
            row_info[iid] = {
                'kind': 'ref', 'plan_idx': pi, 'label': pname,
                'metrics': {
                    'slutvarde': m['slutvarde'], 'lagsta': m['lagsta'],
                    'lagsta_ar': m['lagsta_ar'], 'total': m['total'],
                },
            }
        # Skiljelinje-rad (tom) om vi lagt in ref-rader
        if family_tabs:
            tree.insert(
                '', 'end',
                values=[''] * len(cols),
                tags=('row_a',),
            )

        for i, r in enumerate(top):
            diff = r['slutvarde'] - best
            diff_s = '—' if i == 0 else f'{diff:+,.0f}'.replace(',', ' ') + ' kr'
            tag = 'best' if i == 0 else ('row_a' if i % 2 == 1 else 'row_b')
            count = r.get('_count', 1)
            count_s = str(count) if count > 1 else ''
            values = [
                f'#{i + 1}',
                f'{fmt_kr(r["slutvarde"])} kr',
                count_s,
                f'{fmt_kr(r["lagsta"])} kr',
                str(r['lagsta_ar']),
                f'{fmt_kr(r["total"])} kr',
                diff_s,
            ]
            for var_i, plan_idx in enumerate(r['choices']):
                key = varying_keys[var_i]
                ins = per_plan_map_disp[plan_idx].get(key)
                values.append(_fmt_start_dur(ins))
            iid = tree.insert('', 'end', values=values, tags=(tag,))
            row_info[iid] = {
                'kind': 'mix', 'choices': r['choices'], 'label': f'#{i + 1}',
                'metrics': {
                    'slutvarde': r['slutvarde'], 'lagsta': r['lagsta'],
                    'lagsta_ar': r['lagsta_ar'], 'total': r['total'],
                },
            }

        # Hover-tooltip: visa hela fördelningen (alla försäkringar) för raden
        tree.bind('<Motion>', self._on_mix_row_hover)
        tree.bind('<Leave>', self._on_mix_row_leave)
        # Högerklick: kopiera fördelningstexten till urklipp
        tree.bind('<Button-3>', self._on_mix_row_right_click)
        self._mix_tree = tree

        note = ttk.Label(
            self.mix_body,
            text=(
                'Val-kolumnerna visar försäkringens uttagsstart och längd '
                '(YYYY-MM · N år). "Antal" = hur många kombinationer som gav '
                'samma slutvärde (inom ±50 kr) — bara en representant visas. '
                'När du skapar en ny plan på minpension.se: använd samma '
                'start-datum och uttagslängd som visas för varje försäkring '
                'i bästa raden (#1). Hovra över en rad för att se hela '
                'fördelningen. Högerklick kopierar fördelnings-texten till urklipp.'
            ),
            font=('TkDefaultFont', 9), foreground='#666',
            wraplength=900, justify='left',
        )
        note._mix_result = True
        note.pack(fill='x', pady=(6, 0))

    # ---- Brytpunkt & vård ----

    def _build_analysis_tab(self):
        ctrl = ttk.Frame(self.analysis_tab, padding=(8, 8, 8, 4))
        ctrl.pack(fill='x')
        ttk.Label(
            ctrl, text='Kvar-strategi:', font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=0, column=0, sticky='w', padx=(0, 6))
        # Gemensam med Rankning och Mix (self.compare_kvar_var) — trace:n
        # bygger om rankningen, som i sin tur bygger om den här fliken
        for i, lbl in enumerate(KVAR_LABELS):
            ttk.Radiobutton(
                ctrl, text=lbl, variable=self.compare_kvar_var, value=i,
            ).grid(row=0, column=1 + i, sticky='w', padx=4)
        ttk.Label(
            ctrl, text='Extra vårdkostnad från ålder:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=1, column=0, sticky='w', padx=(0, 6), pady=(6, 0))
        spin = ttk.Spinbox(
            ctrl, textvariable=self.care_from_age_var, from_=65, to=105,
            width=5, command=self._on_care_age_change,
        )
        spin.grid(row=1, column=1, sticky='w', pady=(6, 0))
        spin.bind('<Return>', lambda e: self._on_care_age_change())
        spin.bind('<FocusOut>', lambda e: self._on_care_age_change())

        body = ttk.Frame(self.analysis_tab, padding=(8, 4, 8, 8))
        body.pack(fill='both', expand=True)

        ttk.Label(
            body, text='Brytpunkter — när går en plan om en annan?',
            font=('TkDefaultFont', 10, 'bold'),
        ).pack(anchor='w')
        cols = ('a', 'b', 'cross', 'end', 'lead_a', 'lead_b')
        self.cross_tree = ttk.Treeview(
            body, columns=cols, show='headings', height=6,
        )
        for c, txt, w, anchor in (
            ('a', 'Plan A', 170, 'w'), ('b', 'Plan B', 170, 'w'),
            ('cross', 'Brytpunkter', 330, 'w'),
            ('end', 'Leder vid slutet', 150, 'w'),
            ('lead_a', 'Störst ledning A', 160, 'e'),
            ('lead_b', 'Störst ledning B', 160, 'e'),
        ):
            self.cross_tree.heading(c, text=txt)
            self.cross_tree.column(c, width=w, minwidth=60, anchor=anchor)
        self.cross_tree.tag_configure('row_b', background='#f5f5f5')
        self.cross_tree.pack(fill='x', pady=(4, 2))
        ttk.Label(
            body,
            text=('Brytpunkt = året då den andra planen får mer kvar och '
                  'behåller ledningen tills nästa brytpunkt. Störst ledning = '
                  'hur mycket mer planen som mest har kvar (och vid vilken ålder).'),
            font=('TkDefaultFont', 9), foreground='#666',
            wraplength=1000, justify='left',
        ).pack(anchor='w', pady=(0, 12))

        self.care_title = ttk.Label(
            body, text='Vårdbuffert', font=('TkDefaultFont', 10, 'bold'),
        )
        self.care_title.pack(anchor='w')
        cols = ('plan', 'extra', 'kvar_end', 'runs_out')
        self.care_tree = ttk.Treeview(
            body, columns=cols, show='headings', height=6,
        )
        for c, txt, w, anchor in (
            ('plan', 'Plan', 220, 'w'),
            ('extra', 'Klarar extra kostnad', 220, 'e'),
            ('kvar_end', 'Kvar sista året (utan extra)', 220, 'e'),
            ('runs_out', 'Kvar tar slut (utan extra)', 220, 'w'),
        ):
            self.care_tree.heading(c, text=txt)
            self.care_tree.column(c, width=w, minwidth=60, anchor=anchor)
        self.care_tree.tag_configure('row_b', background='#f5f5f5')
        self.care_tree.tag_configure('best', background='#e0f0d0')
        self.care_tree.pack(fill='x', pady=(4, 2))
        self.care_info = ttk.Label(
            body, text='', font=('TkDefaultFont', 9), foreground='#666',
            wraplength=1000, justify='left',
        )
        self.care_info.pack(anchor='w')

    def _on_care_age_change(self):
        try:
            age = int(self.care_from_age_var.get())
        except (ValueError, tk.TclError):
            return
        age = max(65, min(105, age))
        if age != self.care_from_age_var.get():
            self.care_from_age_var.set(age)
        try:
            state = self.app._read_state()
            state['care_from_age'] = age
            import json as _json
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                _json.dump(state, f, indent=2, ensure_ascii=False)
        except (ValueError, tk.TclError, OSError):
            pass
        self._rebuild_analysis()

    def _rebuild_analysis(self):
        """Fyll Brytpunkt & vård-fliken för valda planer."""
        from plan_analysis import KVAR_ATTRS, care_buffer, crossovers
        if not hasattr(self, 'cross_tree'):
            return
        self.cross_tree.delete(*self.cross_tree.get_children())
        self.care_tree.delete(*self.care_tree.get_children())
        try:
            kvar_idx = int(self.compare_kvar_var.get())
        except (ValueError, tk.TclError):
            kvar_idx = 1
        kvar_attr = KVAR_ATTRS[kvar_idx]
        try:
            from_age = int(self.care_from_age_var.get())
        except (ValueError, tk.TclError):
            from_age = 85

        tab_by_name = {
            t.parsed.plan_name: t for t in self.app.tabs
            if t.parsed and t.parsed.plan_name
        }
        selected = [
            (name, tab_by_name[name]) for name, var in self.plan_vars.items()
            if var.get() and name in tab_by_name
            and tab_by_name[name].calc and tab_by_name[name].calc.yearly
        ]

        def lead_txt(lead):
            if lead is None:
                return '—'
            amount, _year, age = lead
            return f'+{fmt_kr(amount)} kr ({age} år)'

        row = 0
        for i in range(len(selected)):
            for j in range(i + 1, len(selected)):
                (na, ta), (nb, tb) = selected[i], selected[j]
                r = crossovers(ta.calc, tb.calc, kvar_attr)
                names = {'a': na, 'b': nb}
                if r['crossings']:
                    cross = '; '.join(
                        f'{age} år ({year}): {names[who]} går om'
                        for year, age, who in r['crossings']
                    )
                elif r['last_leader']:
                    cross = 'Ingen — samma plan leder hela tiden'
                else:
                    cross = 'Lika'
                end = names.get(r['last_leader'], 'Lika')
                self.cross_tree.insert('', 'end', values=(
                    na, nb, cross, end,
                    lead_txt(r['max_lead_a']), lead_txt(r['max_lead_b']),
                ), tags=('row_b',) if row % 2 else ())
                row += 1
        if len(selected) < 2:
            self.cross_tree.insert('', 'end', values=(
                'Välj minst två planer', '', '', '', '', '',
            ))

        # Vårdbuffert
        sparande = self.app.get_sparande()
        brackets = self.app.get_brackets()
        growth_pct = self.app.get_growth_pct()
        growth_mode = self.app.get_growth_mode()
        end_age = self.app.get_end_age()
        self.care_title.config(
            text=f'Vårdbuffert — hur mycket extra per månad från {from_age} '
                 f'år klarar planen?',
        )
        if sparande is None or not brackets:
            self.care_info.config(text='Ange sparande och utgifter i huvudfönstret.')
            return
        results = []
        for name, tab in selected:
            def calc_fn(b, _parsed=tab.parsed):
                return calculate_plan(
                    _parsed, sparande, b,
                    growth_pct=growth_pct, growth_mode=growth_mode,
                )
            try:
                res = care_buffer(calc_fn, brackets, from_age, kvar_attr)
            except Exception:
                continue
            results.append((name, res))
        best = max(
            (res['extra'] for _, res in results if res['extra'] is not None),
            default=None,
        )
        for k, (name, res) in enumerate(results):
            if res['extra'] is None:
                extra = 'Räcker inte ens utan extra'
            elif res['capped']:
                extra = f'minst {fmt_kr(res["extra"])} kr/mån'
            else:
                extra = f'{fmt_kr(res["extra"])} kr/mån'
            runs_out = (
                f'{res["runs_out_at"][0]} ({res["runs_out_at"][1]} år)'
                if res['runs_out_at'] else 'Räcker hela perioden'
            )
            kvar_end = (
                f'{fmt_kr(res["kvar_end"])} kr' if res['kvar_end'] is not None else '—'
            )
            tag = ('best',) if (best and res['extra'] == best and len(results) > 1) \
                else (('row_b',) if k % 2 else ())
            self.care_tree.insert(
                '', 'end', values=(name, extra, kvar_end, runs_out), tags=tag,
            )
        self.care_info.config(text=(
            f'Klarar extra kostnad = största tillägg till månadsutgifterna från '
            f'{from_age} års ålder som gör att Kvar ({KVAR_LABELS[kvar_idx]}) '
            f'aldrig blir negativt fram till {end_age} år ("Räkna till ålder"). '
            'Räknat i dagens penningvärde, ovanpå den aktiva utgiftsuppsättningen '
            'i huvudfönstret och med samma sparande och tillväxt. Avrundat '
            'nedåt till hundratal. Grön rad = störst buffert.'
        ))

    def _rebuild_ranking(self):
        """Rankning-tabell: sortera valda planer efter valt kvar-mått.
        Metrikerna klämmas mot valt slutår (Spinbox). Ingen approximation —
        bara verkliga siffror från redan beräknade planer."""
        # Brytpunkt & vård beror på samma val (planer, kvar-strategi) och
        # byggs därför om här, så att den hålls i synk överallt.
        try:
            self._rebuild_analysis()
        except tk.TclError:
            pass
        for w in self.rank_body.winfo_children():
            w.destroy()

        kvar_idx = self.rank_kvar_var.get()
        kvar_attr = ('kvar_1', 'kvar_2', 'kvar_3')[kvar_idx]
        metric = self.rank_metric_var.get()

        tab_by_name = {}
        for tab in self.app.tabs:
            if tab.parsed and tab.parsed.plan_name:
                tab_by_name[tab.parsed.plan_name] = tab

        # Uppdatera Spinbox-intervall utifrån valda planers år-täckning
        selected_calcs = []
        for name, var in self.plan_vars.items():
            if not var.get():
                continue
            tab = tab_by_name.get(name)
            if tab and tab.calc and tab.calc.yearly:
                selected_calcs.append(tab.calc)
        if selected_calcs:
            all_years = [y.year for c in selected_calcs for y in c.yearly]
            min_y, max_y = min(all_years), max(all_years)
            self._rank_min_year = min_y
            self._rank_max_year = max_y
            try:
                self.rank_end_year_spin.config(from_=min_y, to=max_y)
                # Sätt default endast om ingen tidigare värde finns (0) eller
                # om värdet är utanför nya intervallet
                cur = self.rank_end_year_var.get()
                if cur == 0 or cur < min_y or cur > max_y:
                    self.rank_end_year_var.set(max_y)
            except tk.TclError:
                pass
        try:
            end_year = int(self.rank_end_year_var.get())
        except (ValueError, tk.TclError):
            end_year = self._rank_max_year
        # Kläm mot giltigt intervall
        end_year = max(self._rank_min_year, min(self._rank_max_year, end_year))
        # Uppdatera hint med ålder vid slutåret (hämtas från första valda plan)
        age_at_end = None
        if selected_calcs:
            for c in selected_calcs:
                for yy in c.yearly:
                    if yy.year == end_year:
                        age_at_end = yy.age
                        break
                if age_at_end is not None:
                    break
        try:
            if age_at_end is not None:
                self.rank_end_year_hint.config(
                    text=f'Välj slutår mellan {self._rank_min_year} och '
                         f'{self._rank_max_year}; ålder {age_at_end} år '
                         f'vid slutår {end_year}',
                )
            else:
                self.rank_end_year_hint.config(
                    text=f'Välj slutår mellan {self._rank_min_year} och '
                         f'{self._rank_max_year}',
                )
        except tk.TclError:
            pass

        rows = []
        for name, var in self.plan_vars.items():
            if not var.get():
                continue
            tab = tab_by_name.get(name)
            if not tab or not tab.calc or not tab.calc.yearly:
                continue
            all_vals = [getattr(y, kvar_attr) for y in tab.calc.yearly]
            all_years = [y.year for y in tab.calc.yearly]
            # Klipp till år <= end_year
            idx_end = None
            for i, yr in enumerate(all_years):
                if yr <= end_year:
                    idx_end = i
                else:
                    break
            if idx_end is None:
                continue
            vals = all_vals[:idx_end + 1]
            years = all_years[:idx_end + 1]
            slut = vals[-1]
            i_min = min(range(len(vals)), key=lambda i: vals[i])
            lagsta = vals[i_min]
            lagsta_ar = years[i_min]
            total = sum(vals)
            rows.append({
                'name': name, 'slutvarde': slut, 'lagsta': lagsta,
                'lagsta_ar': lagsta_ar, 'total': total,
            })

        if not rows:
            ttk.Label(
                self.rank_body,
                text='Välj minst en plan i vänstra panelen för att se rankning.',
                foreground='#666',
            ).pack(pady=20)
            return

        rows.sort(key=lambda r: r[metric], reverse=True)
        best = rows[0][metric]

        cols = ('pos', 'plan', 'slutvarde', 'lagsta', 'lagsta_ar', 'total', 'diff')
        headers = {
            'pos': '#', 'plan': 'Plan',
            'slutvarde': 'Slutvärde',
            'lagsta': 'Lägsta',
            'lagsta_ar': 'År',
            'total': 'Summa alla år',
            'diff': 'Δ mot #1',
        }
        widths = {
            'pos': 40, 'plan': 200,
            'slutvarde': 110, 'lagsta': 110, 'lagsta_ar': 60,
            'total': 130, 'diff': 110,
        }

        tree = ttk.Treeview(
            self.rank_body, columns=cols, show='headings',
            height=max(6, min(len(rows), 20)),
        )
        for c in cols:
            tree.heading(c, text=headers[c])
            anchor = 'w' if c == 'plan' else 'center' if c in ('pos', 'lagsta_ar') else 'e'
            tree.column(c, width=widths[c], minwidth=widths[c], anchor=anchor, stretch=False)
        tree.tag_configure('row_a', background='#ffffff')
        tree.tag_configure('row_b', background='#f5f5f5')
        tree.tag_configure('best', background='#e0f0d0', font=('TkDefaultFont', 9, 'bold'))
        tree.pack(fill='both', expand=True)

        for i, r in enumerate(rows):
            diff = r[metric] - best
            diff_s = '—' if i == 0 else f'{diff:+,.0f}'.replace(',', ' ') + ' kr'
            tag = 'best' if i == 0 else ('row_a' if i % 2 == 1 else 'row_b')
            tree.insert('', 'end', values=(
                f'#{i + 1}', r['name'],
                f'{fmt_kr(r["slutvarde"])} kr',
                f'{fmt_kr(r["lagsta"])} kr',
                str(r['lagsta_ar']),
                f'{fmt_kr(r["total"])} kr',
                diff_s,
            ), tags=(tag,))

        info = ttk.Label(
            self.rank_body,
            text=(
                'Δ mot #1: skillnad i kronor mot den bäst rankade planen '
                'enligt valt mått. Grön rad = #1.'
            ),
            font=('TkDefaultFont', 9), foreground='#666',
            wraplength=800, justify='left',
        )
        info.pack(fill='x', pady=(6, 0))

    def _rebuild_insurance_matrix(self):
        """Bygg om försäkrings-matrisen: rader = försäkring, kolumner = valda planer.
        Rader där uttagslängd skiljer sig markeras — det är typ av skillnad som
        oftast har verklig effekt på graferna."""
        for w in self.ins_tab.winfo_children():
            w.destroy()

        selected_names = [n for n, v in self.plan_vars.items() if v.get()]
        selected_tabs = []
        for tab in self.app.tabs:
            name = tab.parsed.plan_name if (tab.parsed and tab.parsed.plan_name) else ''
            if name in selected_names:
                selected_tabs.append((name, tab))
        if not selected_tabs:
            ttk.Label(
                self.ins_tab,
                text='Välj minst en plan i vänstra panelen.',
                foreground='#666',
            ).pack(pady=20)
            return

        # För varje plan: lista (namn, förekomst-index inom planen, ins-objekt)
        per_plan = []
        for pname, tab in selected_tabs:
            seen = {}
            rows = []
            for ins in tab.parsed.insurances:
                k = seen.get(ins.name, 0)
                seen[ins.name] = k + 1
                rows.append((ins.name, k, ins))
            per_plan.append((pname, rows))

        # Union av (namn, förekomst) — behåll ordningen från första planen först
        all_keys = []
        seen_keys = set()
        for _, rows in per_plan:
            for name, occ, _ in rows:
                k = (name, occ)
                if k not in seen_keys:
                    all_keys.append(k)
                    seen_keys.add(k)

        # Behöver vi #N-suffix på ett visst namn? Ja om något plan har fler än en
        need_suffix = set()
        for _, rows in per_plan:
            per_name_count = {}
            for name, occ, _ in rows:
                per_name_count[name] = per_name_count.get(name, 0) + 1
            for n, c in per_name_count.items():
                if c > 1:
                    need_suffix.add(n)

        # Bygg treeview
        container = ttk.Frame(self.ins_tab)
        container.pack(fill='both', expand=True, padx=4, pady=4)
        container.rowconfigure(0, weight=1)
        container.columnconfigure(0, weight=1)

        cols = tuple(f'plan{i}' for i in range(len(selected_tabs)))
        tree = ttk.Treeview(
            container, columns=cols, show='tree headings',
            height=max(10, len(all_keys) + 1),
        )
        tree.heading('#0', text='Försäkring')
        tree.column('#0', width=220, minwidth=140, anchor='w', stretch=False)
        for i, (pname, _) in enumerate(selected_tabs):
            tree.heading(cols[i], text=pname)
            tree.column(cols[i], width=220, minwidth=140, anchor='w', stretch=False)
        tree.tag_configure('diff', background='#fff3d0')
        tree.tag_configure('dur_diff', background='#ffd3a0',
                           font=('TkDefaultFont', 9, 'bold'))
        tree.tag_configure('row_a', background='#ffffff')
        tree.tag_configure('row_b', background='#f5f5f5')

        vsb = ttk.Scrollbar(container, orient='vertical', command=tree.yview)
        hsb = ttk.Scrollbar(container, orient='horizontal', command=tree.xview)
        tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        tree.grid(row=0, column=0, sticky='nsew')
        vsb.grid(row=0, column=1, sticky='ns')
        hsb.grid(row=1, column=0, sticky='ew')

        def _fmt_dur(dur):
            if dur is None:
                return 'Livet ut'
            y, m = dur
            if y and m:
                return f'{y}å{m}m'
            if y:
                return f'{y} år'
            if m:
                return f'{m} mån'
            return '—'

        def _first_amt(ins):
            if not ins.amounts_before_tax:
                return None
            for a in ins.amounts_before_tax:
                if a:
                    return a
            return None

        for ri, (name, occ) in enumerate(all_keys):
            disp = name if name not in need_suffix else f'{name} #{occ + 1}'
            cells = []
            data = []  # (start, dur, amt) per plan för diff-detektion
            for _, rows in per_plan:
                match = next(
                    (ins for n, o, ins in rows if n == name and o == occ),
                    None,
                )
                if match is None:
                    cells.append('—')
                    data.append(None)
                    continue
                start_s = (
                    f'{match.start[0]}-{match.start[1]:02d}'
                    if match.start else '—'
                )
                dur_s = _fmt_dur(match.duration)
                amt = _first_amt(match)
                if amt:
                    cells.append(f'{start_s} · {dur_s} · {fmt_kr(amt)} kr/mån')
                else:
                    cells.append(f'{start_s} · {dur_s}')
                data.append((match.start, match.duration, amt))

            # Diff-detektion mot första icke-None
            ref = next((d for d in data if d is not None), None)
            has_dur_diff = False
            any_diff = False
            if ref is not None:
                for d in data:
                    if d is None:
                        any_diff = True
                        continue
                    if d != ref:
                        any_diff = True
                    if d[1] != ref[1]:
                        has_dur_diff = True

            tags = ['row_a' if ri % 2 == 0 else 'row_b']
            if has_dur_diff:
                tags = ['dur_diff']
                disp = '⚠ ' + disp
            elif any_diff:
                tags = ['diff']
            tree.insert('', 'end', text=disp, values=cells, tags=tuple(tags))

        # Legend längst ner
        legend = ttk.Frame(self.ins_tab)
        legend.pack(fill='x', padx=4, pady=(0, 4))
        ttk.Label(
            legend, text='⚠ = olik uttagslängd  ',
            font=('TkDefaultFont', 9), foreground='#a06000',
        ).pack(side='left')
        ttk.Label(
            legend, text='(gul = någon skillnad, orange = längd-skillnad)',
            font=('TkDefaultFont', 9), foreground='#666',
        ).pack(side='left')

    def _sync_preset_combo_to_selection(self):
        """Visa matchande preset-namn i dropdown om nuvarande val råkar matcha."""
        if not hasattr(self, 'preset_combo'):
            return
        current_plans = {n for n, v in self.plan_vars.items() if v.get()}
        current_kvar = [v.get() for v in self.kvar_vars]
        match = ''
        for name, preset in self._get_presets().items():
            preset_plans = set(preset.get('plans') or [])
            preset_kvar = preset.get('show_kvar') or []
            preset_kvar = [bool(preset_kvar[i]) if i < len(preset_kvar) else False
                           for i in range(3)]
            if preset_plans == current_plans and preset_kvar == current_kvar:
                match = name
                break
        self.preset_var.set(match)

    def _on_plan_toggle(self, idx):
        """Vanlig klick på plan-checkbox: uppdatera anchor + ändra urval."""
        self._anchor_idx = idx
        self._on_selection_change()

    def _range_action(self, idx, mark: bool):
        """Shift+klick: sätt alla planer mellan anchor och idx till `mark`."""
        if self._anchor_idx is None:
            self._anchor_idx = idx
        lo, hi = sorted([self._anchor_idx, idx])
        for i in range(lo, hi + 1):
            self.plan_vars[self._plan_names_ordered[i]].set(mark)
        self._anchor_idx = idx
        self._on_selection_change()
        return 'break'  # förhindra default Checkbutton-toggle

    # ---- Presets ----

    def _get_presets(self) -> dict:
        presets = (self.app._compare_state or {}).get('presets', {})
        return presets if isinstance(presets, dict) else {}

    def _refresh_preset_combo(self):
        names = sorted(self._get_presets().keys())
        self.preset_combo['values'] = names
        # Behåll nuvarande val om det fortfarande finns
        if self.preset_var.get() not in names:
            self.preset_var.set('')

    def _on_preset_selected(self, event=None):
        name = self.preset_var.get()
        preset = self._get_presets().get(name)
        if not preset:
            return
        plans_to_mark = set(preset.get('plans') or [])
        for pname, var in self.plan_vars.items():
            var.set(pname in plans_to_mark)
        show_kvar = preset.get('show_kvar') or [True, False, False]
        for i, v in enumerate(self.kvar_vars):
            v.set(bool(show_kvar[i]) if i < len(show_kvar) else False)
        self._on_selection_change()
        # Behåll preset-namnet i comboboxen även om presetens planer inte
        # längre finns i appen — annars går det inte att välja och ta bort
        # en föråldrad preset. _on_selection_change → sync råkar annars rensa
        # varibeln eftersom current_plans != preset_plans.
        self.preset_var.set(name)

    def _save_preset(self):
        from tkinter import simpledialog
        existing = self._get_presets()
        # Föreslå nuvarande val om det matchar en preset, annars tom
        suggestion = self.preset_var.get() or ''
        name = simpledialog.askstring(
            "Spara preset",
            "Namn på preset:",
            parent=self.top,
            initialvalue=suggestion,
        )
        if not name:
            return
        name = name.strip()
        if not name:
            return
        if name in existing:
            if not messagebox.askyesno(
                "Skriv över?",
                f"Det finns redan en preset '{name}'. Skriv över?",
                parent=self.top,
            ):
                return
        # Spara nuvarande val i state
        cs = self.app._compare_state or {}
        presets = dict(self._get_presets())
        presets[name] = {
            'plans': [n for n, v in self.plan_vars.items() if v.get()],
            'show_kvar': [v.get() for v in self.kvar_vars],
        }
        cs['presets'] = presets
        self.app._compare_state = cs
        self.app._remember_state()
        self._refresh_preset_combo()
        self.preset_var.set(name)

    def _delete_preset(self):
        name = self.preset_var.get()
        if not name:
            messagebox.showinfo(
                "Ingen preset vald",
                "Välj en preset i listan först.",
                parent=self.top,
            )
            return
        if not messagebox.askyesno(
            "Ta bort preset?",
            f"Ta bort presetn '{name}'?",
            parent=self.top,
        ):
            return
        cs = self.app._compare_state or {}
        presets = dict(self._get_presets())
        presets.pop(name, None)
        cs['presets'] = presets
        self.app._compare_state = cs
        self.app._remember_state()
        self._refresh_preset_combo()
        self.preset_var.set('')

    def _save_state(self):
        # Behåll befintliga presets när nuvarande urval uppdateras
        existing_presets = self._get_presets()
        self.app._compare_state = {
            'plans': [name for name, v in self.plan_vars.items() if v.get()],
            'show_kvar': [v.get() for v in self.kvar_vars],
            'presets': existing_presets,
        }
        self.app._remember_state()

    def _redraw(self):
        self.ax.clear()
        self._lines = []
        self._line_meta = []
        self.hover_line = None
        self.hover_text = None

        kvar_states = [v.get() for v in self.kvar_vars]
        kvar_attrs = ('kvar_1', 'kvar_2', 'kvar_3')
        plot_count = 0

        # Mappa plan_name → tab för snabb uppslagning
        tab_by_name = {}
        for tab in self.app.tabs:
            if tab.parsed and tab.parsed.plan_name:
                tab_by_name[tab.parsed.plan_name] = tab

        sparande = self.app.get_sparande() or 0.0
        # Stabil färgtilldelning: färgen är knuten till planens position i
        # plan_vars (dvs vänsterpanelens ordning), inte till antalet valda.
        # Så att kvarvarande planer behåller sina färger när man kryssar
        # i/ur en annan plan.
        for plan_idx, (name, var) in enumerate(self.plan_vars.items()):
            if not var.get():
                continue
            tab = tab_by_name.get(name)
            if not tab or not tab.calc or not tab.calc.yearly:
                continue
            color = COMPARE_COLORS[plan_idx % len(COMPARE_COLORS)]
            years = [y.year for y in tab.calc.yearly]
            # Startpunkt året innan första plan-år på ursprungssparandet →
            # planer med olika startår blir visuellt jämförbara
            pre_year = years[0] - 1 if years else None
            for k_idx, attr in enumerate(kvar_attrs):
                if not kvar_states[k_idx]:
                    continue
                y_vals = [getattr(y, attr) for y in tab.calc.yearly]
                if pre_year is not None:
                    x_plot = [pre_year] + years
                    y_plot = [sparande] + y_vals
                else:
                    x_plot = years
                    y_plot = y_vals
                line, = self.ax.plot(
                    x_plot, y_plot,
                    label=f"{name} — {KVAR_LABELS[k_idx]}",
                    color=color, linestyle=self.LINESTYLES[k_idx], linewidth=2,
                )
                self._lines.append(line)
                self._line_meta.append({
                    'plan_name': name, 'k_idx': k_idx, 'calc': tab.calc, 'color': color,
                })
                plot_count += 1

        sparande = self.app.get_sparande()
        title = f"Jämför planer — ursprungligt sparande {fmt_kr(sparande)} kr"
        growth_pct = self.app.get_growth_pct()
        if growth_pct > 0:
            title += f' och {growth_pct:g}%'.replace('.', ',') + ' tillväxt'
        self.ax.set_title(title)
        self.ax.set_xlabel('År')
        self.ax.set_ylabel('Kvar av sparande (kr)')
        self.ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: fmt_kr(v)))
        self.ax.grid(True, alpha=0.3)

        if plot_count:
            self.ax.legend(loc='best', fontsize=8)
        else:
            self.ax.text(
                0.5, 0.5, "Välj minst en plan och en graf att visa",
                transform=self.ax.transAxes, ha='center', va='center',
                color='#888', fontsize=11,
            )

        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _render_monthly_income(self):
        """Rita månad-för-månad pensionsinkomst per vald plan."""
        if not hasattr(self, 'monthly_ax'):
            return
        self.monthly_ax.clear()
        self._monthly_lines = []
        self._monthly_line_meta = []
        self._monthly_hover_line = None
        self._monthly_hover_text = None

        tab_by_name = {}
        for tab in self.app.tabs:
            if tab.parsed and tab.parsed.plan_name:
                tab_by_name[tab.parsed.plan_name] = tab

        # Hämta födelsedatum för ålders-beräkning i hover-tooltipen
        self._monthly_birth_year = None
        self._monthly_birth_month = None
        for tab in self.app.tabs:
            if tab.parsed and tab.parsed.birth_year and tab.parsed.birth_month:
                self._monthly_birth_year = tab.parsed.birth_year
                self._monthly_birth_month = tab.parsed.birth_month
                break

        tax_mode = self.monthly_tax_var.get()  # 'before' eller 'after'
        plot_count = 0
        longest_calc = None  # för utgifts-linjen (bredaste x-täckningen)
        # Stabil färgtilldelning — se _redraw() för samma resonemang.
        for plan_idx, (name, var) in enumerate(self.plan_vars.items()):
            if not var.get():
                continue
            tab = tab_by_name.get(name)
            if not tab or not tab.calc or not tab.calc.monthly:
                continue
            color = COMPARE_COLORS[plan_idx % len(COMPARE_COLORS)]
            x_vals = []
            y_vals = []
            for m in tab.calc.monthly:
                x_vals.append(m.year + (m.month - 1) / 12.0)
                if tax_mode == 'before':
                    y_vals.append(m.before_tax or 0)
                else:
                    y_vals.append(m.after_tax or 0)
            if not x_vals:
                continue
            line, = self.monthly_ax.plot(
                x_vals, y_vals, label=name,
                color=color, linewidth=1.5,
            )
            self._monthly_lines.append(line)
            self._monthly_line_meta.append({
                'plan_name': name, 'calc': tab.calc, 'color': color,
                'parsed': tab.parsed, 'x': x_vals, 'y': y_vals,
            })
            if longest_calc is None or len(tab.calc.monthly) > len(longest_calc.monthly):
                longest_calc = tab.calc
            plot_count += 1

        # Utgifter: en gemensam streckad linje. Ålders-baserat så samma för
        # alla planer — vi tar från planen med bredaste tidsspannet.
        if longest_calc is not None:
            exp_x = []
            exp_y = []
            for m in longest_calc.monthly:
                exp_x.append(m.year + (m.month - 1) / 12.0)
                exp_y.append(m.utgifter or 0)
            self.monthly_ax.plot(
                exp_x, exp_y, label='Utgifter',
                color='#c0392b', linewidth=1.6, linestyle='--',
            )
            self._monthly_exp_x = exp_x
            self._monthly_exp_y = exp_y
        else:
            self._monthly_exp_x = None
            self._monthly_exp_y = None

        # Skatte-sänknings-markeringar på x-axeln: detektera år (januari) där
        # effektiv skatt sjunker markant (typ jobbskatteavdrag vid riktålder+1).
        # Använder longest_calc som referens — samma person i alla planer.
        self._monthly_tax_breaks = []
        if longest_calc is not None:
            prev_ratio = None
            for m in longest_calc.monthly:
                if not m.before_tax or m.after_tax is None or m.before_tax <= 0:
                    continue
                ratio = m.after_tax / m.before_tax  # netto-andel (1 - skatt)
                if (prev_ratio is not None and m.month == 1
                        and ratio - prev_ratio > 0.03):
                    # Netto-andel ökar > 3 procentenheter vid årsskifte → skatte-sänkning
                    year_x = m.year
                    self._monthly_tax_breaks.append((year_x, m.age))
                    self.monthly_ax.axvline(
                        x=year_x, color='#5a7', linestyle=':',
                        alpha=0.6, linewidth=1.2,
                    )
                prev_ratio = ratio
            # Text-etiketter under x-axeln för varje sänkning
            if self._monthly_tax_breaks:
                for year_x, age in self._monthly_tax_breaks:
                    self.monthly_ax.annotate(
                        f'{year_x}: lägre skatt ({age} år)',
                        xy=(year_x, 0), xycoords=('data', 'axes fraction'),
                        xytext=(2, -18), textcoords='offset points',
                        fontsize=7, color='#3a7', rotation=0, ha='left',
                    )

        sparande = self.app.get_sparande()
        tax_label = 'efter skatt' if tax_mode == 'after' else 'före skatt'
        self.monthly_ax.set_title(
            f'Pensionsinkomst per månad ({tax_label})',
        )
        self.monthly_ax.set_xlabel('År')
        self.monthly_ax.set_ylabel('kr / mån')
        self.monthly_ax.yaxis.set_major_formatter(
            FuncFormatter(lambda v, _: fmt_kr(v)),
        )
        self.monthly_ax.grid(True, alpha=0.3)
        if plot_count:
            self.monthly_ax.legend(loc='best', fontsize=8)
        else:
            self.monthly_ax.text(
                0.5, 0.5, 'Välj minst en plan i vänstra panelen',
                transform=self.monthly_ax.transAxes,
                ha='center', va='center', color='#888', fontsize=11,
            )
        self.monthly_fig.tight_layout()
        self.monthly_canvas.draw_idle()

    def _on_monthly_hover(self, event):
        if not self._monthly_lines or event.inaxes != self.monthly_ax or event.xdata is None:
            return
        # Position-läsare under grafen
        if event.ydata is not None:
            year_int = int(event.xdata)
            frac = event.xdata - year_int
            month = min(12, max(1, int(frac * 12) + 1))
            y_rounded = round(event.ydata / 100) * 100
            self.monthly_pos_label.config(
                text=f'År {year_int}.{month:02d}:  {fmt_kr(y_rounded)} kr/mån',
            )
        # Snap till närmaste månad — union av alla planers x-värden så
        # hover fungerar även på månader där bara vissa planer har data
        target_x = event.xdata
        all_x = set()
        for meta in self._monthly_line_meta:
            all_x.update(meta['x'])
        if self._monthly_exp_x is not None:
            all_x.update(self._monthly_exp_x)
        if not all_x:
            return
        sorted_x = sorted(all_x)
        idx = min(range(len(sorted_x)), key=lambda i: abs(sorted_x[i] - target_x))
        snap_x = sorted_x[idx]

        if self._monthly_hover_line is None:
            self._monthly_hover_line = self.monthly_ax.axvline(
                x=snap_x, color='#888888', linestyle='--',
                alpha=0.6, linewidth=1,
            )
        else:
            self._monthly_hover_line.set_xdata([snap_x, snap_x])
            self._monthly_hover_line.set_visible(True)

        # Bygg tooltip: en rad per plan med aktuellt kr/mån-värde
        year_int = int(snap_x + 0.001)
        month = int(round((snap_x - year_int) * 12)) + 1
        month = min(12, max(1, month))
        header = f'{year_int}-{month:02d}'
        # Räkna ut ålder (år + månader) från födelsedata om vi har det
        by = getattr(self, '_monthly_birth_year', None)
        bm = getattr(self, '_monthly_birth_month', None)
        if by and bm:
            total = (year_int - by) * 12 + (month - bm)
            if total >= 0:
                years_old = total // 12
                months_old = total % 12
                if months_old == 0:
                    header += f'   ({years_old} år)'
                else:
                    header += f'   ({years_old} år, {months_old} mån)'
        children = [TextArea(header, textprops=dict(fontsize=9, weight='bold'))]
        # Utgift för samma månad (om tillgänglig) — behövs för diff per plan
        exp_val = None
        if self._monthly_exp_x is not None:
            xs = self._monthly_exp_x
            j = min(range(len(xs)), key=lambda i: abs(xs[i] - snap_x))
            exp_val = self._monthly_exp_y[j]
        tax_mode = getattr(self, 'monthly_tax_var', None)
        tax_mode = tax_mode.get() if tax_mode is not None else 'after'
        amt_key = 'after_mo' if tax_mode == 'after' else 'before_mo'

        # Samla per-plan-data först + räkna hur många rader vi skulle rendera
        per_plan_rows = []  # [(meta, j, is_active, per_ins_list)]
        n_rows = 1  # header-rad
        if exp_val is not None:
            n_rows += 1  # utgifts-rad
        for meta in self._monthly_line_meta:
            xs = meta['x']
            j = min(range(len(xs)), key=lambda i: abs(xs[i] - snap_x))
            is_active = abs(xs[j] - snap_x) <= 1 / 24.0
            if is_active and meta.get('parsed'):
                try:
                    per_ins = _monthly_per_insurance_amounts(
                        meta['parsed'], year_int, month,
                    )
                except Exception:
                    per_ins = []
                per_ins = [p for p in per_ins if p.get(amt_key)]
                per_ins.sort(key=lambda p: p.get(amt_key) or 0, reverse=True)
            else:
                per_ins = []
            per_plan_rows.append((meta, j, is_active, per_ins))
            n_rows += 1 + len(per_ins)

        # Bedöm om alla per-försäkrings-rader ryms i canvas. Om inte:
        # fall tillbaka till bara ändringar-listan per plan (kortare).
        try:
            canvas_h = self.monthly_canvas.get_tk_widget().winfo_height()
        except tk.TclError:
            canvas_h = 500
        # Reservera plats för axel-labels och margins (ca 120 px)
        avail_h = max(200, canvas_h - 120)
        # Font 9pt + padding ≈ 15 px per rad
        max_rows = max(10, avail_h // 15)
        show_detail = n_rows <= max_rows

        for meta, j, is_active, per_ins in per_plan_rows:
            if not is_active:
                label = f"{meta['plan_name']}: ej startad"
            else:
                val = meta['y'][j]
                if exp_val is not None:
                    diff = val - exp_val
                    sign = '+' if diff >= 0 else '−'
                    extra = f' ({sign}{fmt_kr(abs(diff))} vs utg.)'
                else:
                    extra = ''
                label = f"{meta['plan_name']}: {fmt_kr(val)}{extra}"
            da = DrawingArea(10, 10, 0, 0)
            da.add_artist(Circle((5, 5), 4, color=meta['color']))
            row = HPacker(
                children=[
                    da,
                    TextArea(label, textprops=dict(fontsize=9)),
                ],
                align='center', pad=0, sep=4,
            )
            children.append(row)
            if not is_active or not meta.get('parsed'):
                continue
            if show_detail:
                for p in per_ins:
                    amt = p.get(amt_key)
                    if not amt:
                        continue
                    children.append(TextArea(
                        f"   • {p['name']}: {fmt_kr(amt)}",
                        textprops=dict(fontsize=8, color='#333'),
                    ))
            else:
                # Fallback: bara ändringar denna månad vs föregående
                try:
                    changes = _monthly_insurance_changes(
                        meta['parsed'], year_int, month,
                    )
                except Exception:
                    changes = []
                for ins_name, delta in changes:
                    prefix = '   +' if delta > 0 else '   −'
                    children.append(TextArea(
                        f"{prefix}{ins_name} ({'+' if delta >= 0 else '−'}"
                        f"{fmt_kr(abs(delta))})",
                        textprops=dict(fontsize=8, color='#555'),
                    ))
        if exp_val is not None:
            da_e = DrawingArea(20, 6, 0, 0)
            da_e.add_artist(Line2D(
                [0, 20], [3, 3], color='#c0392b', linewidth=2, linestyle='--',
            ))
            row = HPacker(
                children=[
                    da_e,
                    TextArea(
                        f'Utgifter: {fmt_kr(exp_val)}',
                        textprops=dict(fontsize=9, weight='bold'),
                    ),
                ],
                align='center', pad=0, sep=4,
            )
            children.append(row)
        content = VPacker(children=children, align='left', pad=2, sep=2)

        xmin, xmax = self.monthly_ax.get_xlim()
        if snap_x < (xmin + xmax) / 2:
            xybox, box_alignment = (10, -10), (0, 1)
        else:
            xybox, box_alignment = (-10, -10), (1, 1)

        if self._monthly_hover_text is not None:
            try:
                self._monthly_hover_text.remove()
            except (AttributeError, ValueError):
                pass
        self._monthly_hover_text = AnnotationBbox(
            content, xy=(snap_x, 0.98),
            xycoords=('data', 'axes fraction'),
            xybox=xybox, boxcoords='offset points',
            box_alignment=box_alignment,
            bboxprops=dict(boxstyle='round,pad=0.4',
                           fc='#ffffe0', ec='#888888', alpha=0.95),
            zorder=10,
        )
        self.monthly_ax.add_artist(self._monthly_hover_text)
        self.monthly_canvas.draw_idle()

    def _on_monthly_leave(self, event):
        if self._monthly_hover_line is not None:
            self._monthly_hover_line.set_visible(False)
        if self._monthly_hover_text is not None:
            self._monthly_hover_text.set_visible(False)
        self.monthly_pos_label.config(text='')
        self.monthly_canvas.draw_idle()

    def _on_hover(self, event):
        if not self._lines or event.inaxes != self.ax or event.xdata is None:
            return
        # Position-läsare (uppdateras pixel-för-pixel, oberoende av popupen)
        if event.ydata is not None:
            year_int = int(event.xdata)
            frac = event.xdata - year_int
            month = min(12, max(1, int(frac * 12) + 1))
            y_rounded = round(event.ydata / 10_000) * 10_000
            self.pos_label.config(
                text=f'År {year_int}.{month}:  {fmt_kr(y_rounded)} kr',
            )
        # Unionera år från alla planer plus deras startpunkter (år innan
        # första kalkyleråret där kurvan börjar på ursprungssparandet).
        real_years = sorted({
            y.year for meta in self._line_meta for y in meta['calc'].yearly
        })
        if not real_years:
            return
        pre_years = sorted({
            meta['calc'].yearly[0].year - 1 for meta in self._line_meta
            if meta['calc'].yearly
        })
        all_years = sorted(set(real_years) | set(pre_years))
        idx = min(range(len(all_years)), key=lambda i: abs(all_years[i] - event.xdata))
        year = all_years[idx]
        is_start = year in pre_years and year not in real_years

        if self.hover_line is None:
            self.hover_line = self.ax.axvline(
                x=year, color='#888888', linestyle='--', alpha=0.6, linewidth=1,
            )
        else:
            self.hover_line.set_xdata([year, year])
            self.hover_line.set_visible(True)

        # Startpunkt för någon plan → visa ursprungssparande + vilka planer
        # som har sin start här
        if is_start:
            sparande = self.app.get_sparande() or 0.0
            starting_plans = [
                meta['plan_name'] for meta in self._line_meta
                if meta['calc'].yearly
                and meta['calc'].yearly[0].year - 1 == year
            ]
            # Dedup medan ordning bevaras
            seen = set()
            unique_plans = []
            for p in starting_plans:
                if p not in seen:
                    seen.add(p)
                    unique_plans.append(p)
            children = [
                TextArea(f'År {year} (start)',
                         textprops=dict(fontsize=9, weight='bold')),
                TextArea(f'Ursprungssparande: {fmt_kr(sparande)}',
                         textprops=dict(fontsize=9)),
            ]
            for p in unique_plans:
                children.append(TextArea(
                    f'Startar: {p}', textprops=dict(fontsize=9, style='italic'),
                ))
            content = VPacker(children=children, align='left', pad=2, sep=2)
            xmin, xmax = self.ax.get_xlim()
            if year < (xmin + xmax) / 2:
                xybox, box_alignment = (10, -10), (0, 1)
            else:
                xybox, box_alignment = (-10, -10), (1, 1)
            if self.hover_text is not None:
                try:
                    self.hover_text.remove()
                except (AttributeError, ValueError):
                    pass
            self.hover_text = AnnotationBbox(
                content, xy=(year, 0.98),
                xycoords=('data', 'axes fraction'),
                xybox=xybox, boxcoords='offset points',
                box_alignment=box_alignment,
                bboxprops=dict(boxstyle='round,pad=0.4',
                               fc='#ffffe0', ec='#888888', alpha=0.95),
                zorder=10,
            )
            self.ax.add_artist(self.hover_text)
            self.canvas.draw_idle()
            return

        # Gruppera linjer per plan_name
        by_plan = {}
        for line, meta in zip(self._lines, self._line_meta):
            by_plan.setdefault(meta['plan_name'], []).append(meta)

        # Plocka åldern från första planen som har data för året (de flesta
        # jämförelser gäller samma person, så åldern är gemensam)
        first_age = None
        for meta in self._line_meta:
            yd = next((y for y in meta['calc'].yearly if y.year == year), None)
            if yd is not None:
                first_age = yd.age
                break
        year_label = f"År {year}, {first_age} år" if first_age is not None else f"År {year}"
        children = [TextArea(year_label, textprops=dict(fontsize=9, weight='bold'))]

        # Samla per-plan data först (utan att bygga textareas) så vi kan räkna
        # ut vilken plan som ligger överst per kvar-strategi. Bygg sedan
        # textareas med ★-markering vid den överst-planens värde.
        sparande = self.app.get_sparande() or 0.0
        plan_values = {}  # plan_name → {k_idx: value}
        plan_blocks = []  # [(name, color, is_plan_start, per_kvar_dict)]
        for name, metas in by_plan.items():
            calc = metas[0]['calc']
            if not calc.yearly:
                continue
            plan_pre_year = calc.yearly[0].year - 1
            year_data = next((y for y in calc.yearly if y.year == year), None)
            # Startpunkt för just DENNA plan? → visa ursprungssparandet
            is_plan_start = year_data is None and year == plan_pre_year
            if year_data is None and not is_plan_start:
                continue
            color = metas[0]['color']
            per_kvar = {}
            for meta in metas:
                k_idx = meta['k_idx']
                if is_plan_start:
                    val = sparande
                else:
                    val = (year_data.kvar_1, year_data.kvar_2, year_data.kvar_3)[k_idx]
                per_kvar[k_idx] = val
            plan_blocks.append((name, color, is_plan_start, per_kvar))
            plan_values[name] = per_kvar

        # För varje k_idx: hitta max- och min-värdet (ignorera startpunkter
        # eftersom alla startar på samma sparande — inte meningsfullt).
        # Avrundning till närmaste krona så att flera planer som råkar dela
        # samma värde (efter tillväxt-räkning) alla markeras.
        max_val_per_k = {}
        min_val_per_k = {}
        for name, _, is_plan_start, per_kvar in plan_blocks:
            if is_plan_start:
                continue
            for k_idx, val in per_kvar.items():
                val_r = round(val)
                if k_idx not in max_val_per_k or val_r > max_val_per_k[k_idx]:
                    max_val_per_k[k_idx] = val_r
                if k_idx not in min_val_per_k or val_r < min_val_per_k[k_idx]:
                    min_val_per_k[k_idx] = val_r

        # Nu bygg textareas i ursprunglig plan-ordning med markering
        for name, color, is_plan_start, per_kvar in plan_blocks:
            da = DrawingArea(10, 10, 0, 0)
            da.add_artist(Circle((5, 5), 4, color=color))
            label_text = f'{name} (start)' if is_plan_start else name
            header = HPacker(
                children=[da, TextArea(label_text,
                                       textprops=dict(fontsize=9, weight='bold'))],
                align='center', pad=0, sep=4,
            )
            children.append(header)
            for k_idx in sorted(per_kvar.keys()):
                val = per_kvar[k_idx]
                max_v = max_val_per_k.get(k_idx)
                min_v = min_val_per_k.get(k_idx)
                # Bara markera när det finns skillnad mellan planerna;
                # om alla är lika är max == min och markering blir menlös.
                has_spread = (max_v is not None and min_v is not None
                              and max_v != min_v)
                val_r = round(val)
                is_top = (has_spread and val_r == max_v and not is_plan_start)
                is_low = (has_spread and val_r == min_v and not is_plan_start)
                if is_top:
                    marker = '  ★ högst'
                elif is_low:
                    diff = val_r - max_v  # negativ
                    diff_s = f'−{fmt_kr(abs(diff))}'
                    marker = f'  ★ lägst ({diff_s})'
                elif has_spread and not is_plan_start:
                    diff = val_r - max_v  # negativ
                    diff_s = f'−{fmt_kr(abs(diff))}'
                    marker = f'  ({diff_s})'
                else:
                    marker = ''
                children.append(TextArea(
                    f"   {KVAR_LABELS[k_idx]}: {fmt_kr(val)}{marker}",
                    textprops=dict(
                        fontsize=9,
                        weight='bold' if (is_top or is_low) else 'normal',
                    ),
                ))

        # Skillnad mellan planer: bara när exakt 2 planer visas i grafen —
        # annars blir det svårläst (N×N-jämförelser)
        if len(plan_values) == 2:
            names = list(plan_values.keys())
            a_name, b_name = names
            a_vals, b_vals = plan_values[a_name], plan_values[b_name]
            common_k = sorted(set(a_vals.keys()) & set(b_vals.keys()))
            if common_k:
                children.append(TextArea(
                    f"Skillnad ({a_name} − {b_name}):",
                    textprops=dict(fontsize=9, weight='bold'),
                ))
                for k_idx in common_k:
                    diff = a_vals[k_idx] - b_vals[k_idx]
                    sign = '+' if diff >= 0 else '−'
                    children.append(TextArea(
                        f"   {KVAR_LABELS[k_idx]}: {sign}{fmt_kr(abs(diff))}",
                        textprops=dict(fontsize=9),
                    ))

        content = VPacker(children=children, align='left', pad=2, sep=2)

        xmin, xmax = self.ax.get_xlim()
        if year < (xmin + xmax) / 2:
            xybox, box_alignment = (10, -10), (0, 1)
        else:
            xybox, box_alignment = (-10, -10), (1, 1)

        if self.hover_text is not None:
            try:
                self.hover_text.remove()
            except Exception:
                pass
        self.hover_text = AnnotationBbox(
            content, xy=(year, 0.98),
            xycoords=('data', 'axes fraction'),
            xybox=xybox, boxcoords='offset points',
            box_alignment=box_alignment,
            bboxprops=dict(boxstyle='round,pad=0.4', fc='#ffffe0', ec='#888888', alpha=0.95),
            zorder=10,
        )
        self.ax.add_artist(self.hover_text)
        self.canvas.draw_idle()

    def _on_leave(self, event):
        if self.hover_line is not None:
            self.hover_line.set_visible(False)
        if self.hover_text is not None:
            try:
                self.hover_text.remove()
            except Exception:
                pass
            self.hover_text = None
        if hasattr(self, 'pos_label'):
            self.pos_label.config(text='')
        self.canvas.draw_idle()

    def _add_plan_row(self, name, idx):
        """Bygg en checkbox-rad för en plan i vänsterspalten (kallas både
        vid init och när nya planer läggs till efter fönstret öppnats)."""
        var = self.plan_vars[name]
        row = ttk.Frame(self._plans_frame)
        row.pack(anchor='w', fill='x')
        swatch = tk.Label(
            row, text='  ', bg=self._plans_neutral_bg, width=2,
            relief='solid', borderwidth=1,
        )
        swatch.pack(side='left', padx=(0, 4))
        self._plan_color_swatches[name] = swatch
        cb = ttk.Checkbutton(
            row, text=name, variable=var,
            command=lambda i=idx: self._on_plan_toggle(i),
        )
        cb.pack(side='left', anchor='w')
        cb.bind('<Shift-Button-1>',
                lambda e, i=idx: self._range_action(i, True))
        cb.bind('<Shift-Button-3>',
                lambda e, i=idx: self._range_action(i, False))
        cb.bind('<Button-3>',
                lambda e, n=name: self._show_plan_context_menu(e, n))

        def updater(*_):
            if self.plan_vars[name].get():
                swatch.configure(
                    bg=COMPARE_COLORS[idx % len(COMPARE_COLORS)],
                )
            else:
                swatch.configure(bg=self._plans_neutral_bg)
        var.trace_add('write', updater)
        updater()

    def _show_plan_context_menu(self, event, plan_name):
        """Kontextmeny vid högerklick på en plan-checkbox. Låter användaren
        ta bort planen (fungerar som Arkiv → Stäng plan i huvudfönstret).
        Bara aktivt för planer som INTE hämtats från minpension.se — hämtade
        planer ska tas bort där de finns för att inte råka radera data."""
        tab = next(
            (t for t in self.app.tabs
             if t.parsed and t.parsed.plan_name == plan_name),
            None,
        )
        if tab is None:
            return
        menu = tk.Menu(self.top, tearoff=False)
        if tab.fetched_at:
            menu.add_command(
                label=f'Hämtad {tab.fetched_at} — ta bort i huvudfönstret',
                state='disabled',
            )
        else:
            menu.add_command(
                label=f'Ta bort "{plan_name}"',
                command=lambda t=tab: self.app.close_tab(t),
            )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        # Undertryck default Button-3-hantering (som Shift-versionen ovan
        # kan ha triggat) genom att returnera 'break'
        return 'break'

    def _sync_plan_rows_with_tabs(self):
        """Sync plan_vars och UI-rader mot app.tabs. Hanterar både nya och
        stängda planer. Returnerar True om något ändrats."""
        current_names = []
        for tab in self.app.tabs:
            name = tab.parsed.plan_name if (tab.parsed and tab.parsed.plan_name) else ''
            if name:
                current_names.append(name)
        if current_names == self._plan_names_ordered:
            return False

        # Bevara plan_vars för planer som fortfarande finns
        cs = self.app._compare_state or {}
        saved_plans = set(cs.get('plans') or [])
        new_vars = {}
        for name in current_names:
            if name in self.plan_vars:
                new_vars[name] = self.plan_vars[name]
            else:
                default = (name in saved_plans) if saved_plans else True
                new_vars[name] = tk.BooleanVar(value=default)
        self.plan_vars = new_vars
        self._plan_names_ordered = list(current_names)
        self._anchor_idx = None

        # Riv alla existerande rader och bygg om (så att row-index blir rätt
        # efter borttagningar — _on_plan_toggle/_range_action använder idx)
        for child in list(self._plans_frame.winfo_children()):
            child.destroy()
        self._plan_color_swatches.clear()
        for i, name in enumerate(self._plan_names_ordered):
            self._add_plan_row(name, i)
        return True

    def refresh_from_data(self):
        """Anropas av appen när planer/data ändrats; rita om diagrammet,
        bygg om försäkrings-matrisen och rankningen."""
        changed = self._sync_plan_rows_with_tabs()
        self._redraw()
        self._render_monthly_income()
        self._rebuild_insurance_matrix()
        self._rebuild_ranking()
        if changed:
            self._rebuild_mix_families()
        # Sync även Föreslå plan-fönstret om öppet
        sw = getattr(self.app, '_suggest_window', None)
        if sw is not None:
            try:
                sw._refresh_suggest_bases()
                sw._rebuild_suggest_lock_table()
                sw._refresh_manual_bases()
            except tk.TclError:
                pass

    def _apply_initial_geometry(self):
        """Återställ senast använd position/storlek, annars centrera på huvudfönstret."""
        state = self.app._read_state()
        saved = state.get('compare_window_geometry')
        if isinstance(saved, str) and '+' in saved:
            try:
                self.top.geometry(saved)
                return
            except tk.TclError:
                pass
        # Default: centrera på huvudfönstret (samma skärm vid multi-monitor)
        self.app.root.update_idletasks()
        main_x = self.app.root.winfo_x()
        main_y = self.app.root.winfo_y()
        main_w = self.app.root.winfo_width()
        main_h = self.app.root.winfo_height()
        cw, ch = 1200, 700
        x = main_x + max(0, (main_w - cw) // 2)
        y = main_y + max(0, (main_h - ch) // 2)
        self.top.geometry(f'{cw}x{ch}+{x}+{y}')

    def _on_close(self):
        # Spara fönstrets position/storlek inför nästa öppning
        self.app._compare_window_geometry = self.top.geometry()
        self._save_state()
        self.app._compare_window = None
        self.top.destroy()
