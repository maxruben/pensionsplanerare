"""SuggestPlanWindow: fönstret "Planera uttag" (förslag på uttagsplan via
optimeraren och manuell redigering).
"""

import json
import tkinter as tk
from tkinter import ttk

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
from matplotlib.ticker import FixedLocator, FuncFormatter, MultipleLocator

import calc
import app_common
from app_common import KVAR_LABELS
from calc import (
    _approx_capital_kr_months, _earliest_allman_from_birth,
    _is_allman_pension, _monthly_from_new_config, calculate_plan, fmt_kr,
)
from optimizer import _synth_optimized_plan, optimize_plan_greedy


class SuggestPlanWindow:
    """Fristående fönster "Planera uttag" med två flikar:
      - Föreslå (automatiskt): greedy-optimering
      - Planera manuellt: sätt start+längd per försäkring med grafiskt
        gränssnitt (Gantt-graf), räkna om resultat direkt.

    Båda flikar producerar en syntetisk plan som kan skapas som ny plan-flik
    i huvudfönstret."""

    def __init__(self, app):
        self.app = app
        self.top = tk.Toplevel(app.root)
        self.top.title("Planera uttag")
        self._apply_initial_geometry()
        self.top.protocol('WM_DELETE_WINDOW', self._on_close)

        # Egen slutårs- och kvar-variabel (inte delad med Jämför-fönstret)
        state = self._read_state_safe()
        try:
            saved_end = int(state.get('suggest_end_year', 0) or 0)
        except (ValueError, TypeError):
            saved_end = 0
        self.suggest_end_year_var = tk.IntVar(value=saved_end or 2050)
        self.suggest_end_year_var.trace_add(
            'write', lambda *_: self._save_end_year(),
        )
        try:
            saved_kvar = int(state.get('suggest_kvar', 1))
        except (ValueError, TypeError):
            saved_kvar = 1
        self.suggest_kvar_var = tk.IntVar(value=saved_kvar)
        self.suggest_kvar_var.trace_add(
            'write', lambda *_: self._save_kvar(),
        )

        self._build_layout()
        self._refresh_suggest_bases()
        self._refresh_manual_bases()
        # Trigga initial bygg-av-tabell + graf om saved base fortfarande gäller
        # (trace_add fyrar inte om StringVar.set() sätter samma värde)
        if self.manual_base_var.get():
            self._on_manual_base_changed()

    def _read_state_safe(self):
        try:
            return self.app._read_state()
        except Exception:
            return {}

    def _save_end_year(self):
        try:
            state = self.app._read_state()
            state['suggest_end_year'] = int(self.suggest_end_year_var.get())
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (ValueError, tk.TclError, OSError):
            pass

    def _save_kvar(self):
        try:
            state = self.app._read_state()
            state['suggest_kvar'] = int(self.suggest_kvar_var.get())
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (ValueError, tk.TclError, OSError):
            pass

    def _apply_initial_geometry(self):
        state = self._read_state_safe()
        saved = state.get('suggest_window_geometry')
        if isinstance(saved, str) and '+' in saved:
            try:
                self.top.geometry(saved)
                return
            except tk.TclError:
                pass
        self.app.root.update_idletasks()
        main_x = self.app.root.winfo_x()
        main_y = self.app.root.winfo_y()
        main_w = self.app.root.winfo_width()
        main_h = self.app.root.winfo_height()
        cw, ch = 1100, 800
        x = main_x + max(0, (main_w - cw) // 2)
        y = main_y + max(0, (main_h - ch) // 2)
        self.top.geometry(f'{cw}x{ch}+{x}+{y}')

    def _on_close(self):
        try:
            state = self.app._read_state()
            state['suggest_window_geometry'] = self.top.geometry()
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (tk.TclError, OSError):
            pass
        # Städa upp manuell tooltip om den finns
        try:
            self._hide_manual_tooltip()
        except (AttributeError, tk.TclError):
            pass
        self.app._suggest_window = None
        self.top.destroy()

    def _build_layout(self):
        """Yttre struktur: Notebook med två flikar."""
        self.notebook = ttk.Notebook(self.top)
        self.notebook.pack(fill='both', expand=True)

        self.suggest_tab_frame = ttk.Frame(self.notebook)
        self.notebook.add(self.suggest_tab_frame, text='Föreslå (automatisk)')
        self._build_suggest_content(self.suggest_tab_frame)

        self.manual_tab_frame = ttk.Frame(self.notebook)
        self.notebook.add(self.manual_tab_frame, text='Planera manuellt')
        self._build_manual_content(self.manual_tab_frame)

        # Återställ senast använd flik och spara ändringar
        saved_tab = self._read_state_safe().get('plan_uttag_active_tab', 'suggest')
        if saved_tab == 'manual':
            try:
                self.notebook.select(self.manual_tab_frame)
            except tk.TclError:
                pass
        self.notebook.bind('<<NotebookTabChanged>>',
                           self._on_plan_uttag_tab_changed)

    def _on_plan_uttag_tab_changed(self, event):
        try:
            sel = self.notebook.select()
            name = 'manual' if sel == str(self.manual_tab_frame) else 'suggest'
            state = self.app._read_state()
            state['plan_uttag_active_tab'] = name
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (tk.TclError, OSError):
            pass

    def _build_suggest_content(self, parent):
        # Scrollbar runt hela innehållet — under körning växer body med graf
        # och tabell, och användaren kan behöva scrolla för att se allt.
        container = ttk.Frame(parent)
        container.pack(fill='both', expand=True)
        canvas = tk.Canvas(container, borderwidth=0, highlightthickness=0)
        vscroll = ttk.Scrollbar(
            container, orient='vertical', command=canvas.yview,
        )
        canvas.configure(yscrollcommand=vscroll.set)
        canvas.pack(side='left', fill='both', expand=True)
        vscroll.pack(side='right', fill='y')
        inner = ttk.Frame(canvas)
        inner_id = canvas.create_window((0, 0), window=inner, anchor='nw')

        def _on_inner_configure(event):
            canvas.configure(scrollregion=canvas.bbox('all'))
        inner.bind('<Configure>', _on_inner_configure)

        def _on_canvas_configure(event):
            # Sträck inner-Framen till canvas-bredden så innehållet inte klipps
            canvas.itemconfigure(inner_id, width=event.width)
        canvas.bind('<Configure>', _on_canvas_configure)

        # Musehjul: scrolla bara när markören är inuti fönstret
        def _on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), 'units')
        canvas.bind('<Enter>',
                    lambda _e: canvas.bind_all('<MouseWheel>', _on_mousewheel))
        canvas.bind('<Leave>',
                    lambda _e: canvas.unbind_all('<MouseWheel>'))
        self.top.bind('<Destroy>',
                      lambda e: (e.widget is self.top) and canvas.unbind_all('<MouseWheel>'))

        warn = tk.Frame(inner, bg='#fff3cd')
        warn.pack(fill='x')
        tk.Label(
            warn,
            text='⚠  EXPERIMENTELL FUNKTION  —  '
                 'Programmet försöker hitta bästa (start, längd) per försäkring '
                 'via greedy-sökning. Beloppen approximeras genom kapital-bevarande '
                 'linjär skalning. Använd resultatet som en riktlinje för att '
                 'hämta en ny plan från minpension.se och justera därifrån.',
            bg='#fff3cd', fg='#7a5900',
            font=('TkDefaultFont', 9, 'bold'),
            wraplength=900, justify='left', padx=8, pady=6,
        ).pack(fill='x')

        # Inställningar
        ctrl = ttk.Frame(inner, padding=(8, 8, 8, 4))
        ctrl.pack(fill='x')

        ttk.Label(
            ctrl, text='Utgångsplan:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=0, column=0, sticky='w', padx=(0, 6))
        saved_base = ''
        try:
            saved_base = self.app._read_state().get(
                'suggest_base_name', '',
            ) or ''
        except (AttributeError, tk.TclError):
            saved_base = ''
        self.suggest_base_var = tk.StringVar(value=saved_base)
        self.suggest_base_combo = ttk.Combobox(
            ctrl, textvariable=self.suggest_base_var,
            state='readonly', width=30,
        )
        self.suggest_base_combo.grid(row=0, column=1, sticky='w', columnspan=3)
        self.suggest_base_var.trace_add(
            'write', lambda *_: self._save_suggest_base(),
        )

        ttk.Label(
            ctrl, text='Allmän pension tidigast från (år-mån):',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=1, column=0, sticky='w', padx=(0, 6), pady=(6, 0))
        st_all = self._read_state_safe()
        try:
            sy_saved = int(st_all.get('suggest_allman_year', 2028) or 2028)
        except (ValueError, TypeError):
            sy_saved = 2028
        try:
            sm_saved = int(st_all.get('suggest_allman_month', 5) or 5)
        except (ValueError, TypeError):
            sm_saved = 5
        self.suggest_allman_year_var = tk.IntVar(value=sy_saved)
        self.suggest_allman_month_var = tk.IntVar(value=sm_saved)
        self.suggest_allman_year_var.trace_add(
            'write', lambda *_: self._save_suggest_allman(),
        )
        self.suggest_allman_month_var.trace_add(
            'write', lambda *_: self._save_suggest_allman(),
        )
        ttk.Spinbox(
            ctrl, textvariable=self.suggest_allman_year_var,
            from_=2020, to=2040, width=6,
        ).grid(row=1, column=1, sticky='w', pady=(6, 0))
        ttk.Spinbox(
            ctrl, textvariable=self.suggest_allman_month_var,
            from_=1, to=12, width=4,
        ).grid(row=1, column=2, sticky='w', padx=(4, 0), pady=(6, 0))
        ttk.Label(
            ctrl,
            text='(3 år före riktålder för Inkomst- och Premiepension)',
            font=('TkDefaultFont', 9), foreground='#666',
        ).grid(row=1, column=3, sticky='w', padx=(8, 0), pady=(6, 0))

        # Kvar-strategi (egen — inte delad med Jämför-fönstret)
        ttk.Label(
            ctrl, text='Kvar-strategi:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=2, column=0, sticky='w', padx=(0, 6), pady=(6, 0))
        for i, lbl in enumerate(KVAR_LABELS):
            ttk.Radiobutton(
                ctrl, text=lbl, variable=self.suggest_kvar_var, value=i,
            ).grid(row=2, column=1 + i, sticky='w', padx=4, pady=(6, 0))

        # Optimera för
        ttk.Label(
            ctrl, text='Optimera för:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=3, column=0, sticky='w', pady=(6, 0))
        saved_metric = 'min'
        try:
            saved_metric = self.app._read_state().get(
                'suggest_metric', 'min',
            ) or 'min'
        except (AttributeError, tk.TclError):
            pass
        self.suggest_metric_var = tk.StringVar(value=saved_metric)
        self.suggest_metric_var.trace_add(
            'write', lambda *_: self._save_suggest_metric(),
        )
        metrics = [
            ('end', 'Slutvärde'),
            ('min', 'Lägsta värde'),
            ('total', 'Total'),
            ('match', 'Matcha utgifter'),
            ('balanced', 'Balanserad'),
        ]
        for i, (val, lbl) in enumerate(metrics):
            ttk.Radiobutton(
                ctrl, text=lbl, variable=self.suggest_metric_var, value=val,
            ).grid(row=3, column=1 + i, sticky='w', padx=4, pady=(6, 0))
        ttk.Label(
            ctrl,
            text='(Slutvärde: skjuter uttag framåt. Lägsta: jämnar dippar. '
                 'Total: mellanvariant. Matcha: min. månatliga underskott. '
                 'Balanserad: blandar Match + Slutvärde via balans nedan.)',
            font=('TkDefaultFont', 8), foreground='#666',
        ).grid(row=4, column=1, columnspan=5, sticky='w', padx=4)

        # Balans
        saved_balance = 50
        try:
            saved_balance = int(self.app._read_state().get(
                'suggest_balance', 50,
            ) or 50)
        except (ValueError, tk.TclError, AttributeError):
            saved_balance = 50
        ttk.Label(
            ctrl, text='Balans (Match ↔ Slutvärde):',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=5, column=0, sticky='w', pady=(6, 0))
        self.suggest_balance_var = tk.IntVar(value=saved_balance)
        self.suggest_balance_var.trace_add(
            'write', lambda *_: self._save_suggest_balance(),
        )
        ttk.Spinbox(
            ctrl, textvariable=self.suggest_balance_var,
            from_=0, to=100, increment=5, width=6,
        ).grid(row=5, column=1, sticky='w', pady=(6, 0), padx=(6, 0))
        ttk.Label(
            ctrl,
            text='(0 = pure Match, 100 = pure Slutvärde, 50 = balanserad. '
                 'Bara aktiv för "Balanserad"-mode.)',
            font=('TkDefaultFont', 8), foreground='#666',
        ).grid(row=5, column=2, columnspan=4, sticky='w', padx=(8, 0), pady=(6, 0))

        # Sparande-golv
        ttk.Label(
            ctrl, text='Min sparande (kr):',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=6, column=0, sticky='w', pady=(6, 0))
        saved_floor = self._read_state_safe().get('suggest_floor', '') or ''
        self.suggest_floor_var = tk.StringVar(value=str(saved_floor))
        self.suggest_floor_var.trace_add(
            'write', lambda *_: self._save_suggest_floor(),
        )
        ttk.Entry(
            ctrl, textvariable=self.suggest_floor_var, width=12,
        ).grid(row=6, column=1, sticky='w', pady=(6, 0), padx=(6, 0))
        ttk.Label(
            ctrl,
            text='(Sparandet får inte gå under detta någon gång. '
                 'Tomt = ingen gräns.)',
            font=('TkDefaultFont', 8), foreground='#666',
        ).grid(row=6, column=2, columnspan=4, sticky='w', padx=(8, 0), pady=(6, 0))

        # Slutår (egen)
        ttk.Label(
            ctrl, text='Slutår för optimering:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=7, column=0, sticky='w', pady=(6, 0))
        ttk.Spinbox(
            ctrl, textvariable=self.suggest_end_year_var,
            from_=2020, to=2100, width=8,
        ).grid(row=7, column=1, sticky='w', pady=(6, 0), padx=(6, 0))
        self.suggest_end_year_hint = ttk.Label(
            ctrl, text='', font=('TkDefaultFont', 9), foreground='#666',
        )
        self.suggest_end_year_hint.grid(
            row=7, column=2, columnspan=4, sticky='w',
            padx=(8, 0), pady=(6, 0),
        )
        self.suggest_end_year_var.trace_add(
            'write', lambda *_: self._update_suggest_end_year_hint(),
        )
        self.suggest_base_var.trace_add(
            'write', lambda *_: self._update_suggest_end_year_hint(),
        )

        self.suggest_run_btn = ttk.Button(
            ctrl, text='Föreslå plan', command=self._run_suggest,
        )
        self.suggest_run_btn.grid(row=8, column=0, sticky='w', pady=(8, 0))
        self.suggest_status = ttk.Label(
            ctrl, text='', font=('TkDefaultFont', 9), foreground='#555',
        )
        self.suggest_status.grid(
            row=8, column=1, columnspan=5, sticky='w', padx=(8, 0), pady=(8, 0),
        )

        # Lås-tabell
        lock_wrap = ttk.LabelFrame(
            inner,
            text=' Lås försäkringar (behåller start + längd oförändrat) ',
            padding=(8, 4, 8, 6),
        )
        lock_wrap.pack(fill='x', padx=8, pady=(4, 0))
        self.suggest_lock_frame = ttk.Frame(lock_wrap)
        self.suggest_lock_frame.pack(fill='x')
        self.suggest_lock_vars = {}
        saved_locked = []
        try:
            saved_locked = self.app._read_state().get(
                'suggest_locked_names', []
            ) or []
        except (AttributeError, tk.TclError):
            saved_locked = []
        self._suggest_saved_locked = set(saved_locked)
        self.suggest_base_var.trace_add(
            'write', lambda *_: self._on_suggest_base_changed(),
        )

        # Body
        self.suggest_body = ttk.Frame(inner)
        self.suggest_body.pack(fill='both', expand=True, padx=8, pady=4)

        # State
        self._suggest_cancel = False
        self._suggest_running = False
        self._suggest_last_result = None
        self._update_suggest_end_year_hint()
        # Bygg lås-tabellen vid öppning (trace_add på base_var triggas inte
        # vid första set() innan tracen bundits)
        self._rebuild_suggest_lock_table()

    # Alla suggest-metoderna nedan är kopierade från CompareWindow
    # och lätt anpassade (self.top pekar nu på egen Toplevel).

    def _on_suggest_base_changed(self):
        self._suggest_last_result = None
        for w in list(self.suggest_body.winfo_children()):
            w.destroy()
        self._rebuild_suggest_lock_table()
        self._update_suggest_end_year_hint()

    def _rebuild_suggest_lock_table(self):
        for w in list(self.suggest_lock_frame.winfo_children()):
            w.destroy()
        base_name = self.suggest_base_var.get()
        base_tab = next(
            (t for t in self.app.tabs
             if t.parsed and t.parsed.plan_name == base_name),
            None,
        )
        if base_tab is None or base_tab.parsed is None:
            ttk.Label(
                self.suggest_lock_frame,
                text='(Välj en utgångsplan för att se försäkringar)',
                font=('TkDefaultFont', 9), foreground='#888',
            ).pack(anchor='w')
            return
        prev_locked = {
            name for name, v in self.suggest_lock_vars.items() if v.get()
        }
        if not prev_locked and self._suggest_saved_locked:
            prev_locked = set(self._suggest_saved_locked)
            self._suggest_saved_locked = set()

        self.suggest_lock_vars = {}
        header = ttk.Frame(self.suggest_lock_frame)
        header.pack(fill='x', pady=(0, 4))
        ttk.Button(
            header, text='Lås allmän pension',
            command=self._lock_allman_pension,
        ).pack(side='left')
        ttk.Button(
            header, text='Lås Livet ut',
            command=self._lock_lifetime,
        ).pack(side='left', padx=(6, 0))
        ttk.Button(
            header, text='Lås alla',
            command=lambda: self._lock_all(True),
        ).pack(side='left', padx=(6, 0))
        ttk.Button(
            header, text='Lås inga',
            command=lambda: self._lock_all(False),
        ).pack(side='left', padx=(6, 0))

        grid = ttk.Frame(self.suggest_lock_frame)
        grid.pack(fill='x')
        n = len(base_tab.parsed.insurances)
        half = (n + 1) // 2
        for i, ins in enumerate(base_tab.parsed.insurances):
            col = 0 if i < half else 1
            row = i if col == 0 else (i - half)
            var = tk.BooleanVar(value=ins.name in prev_locked)
            var.trace_add('write', lambda *_: self._save_suggest_locked())
            self.suggest_lock_vars[ins.name] = var
            start = f'{ins.start[0]}-{ins.start[1]:02d}' if ins.start else '?'
            if ins.duration is None:
                dur = 'Livet ut'
            else:
                dur = f'{ins.duration[0]} år'
                if ins.duration[1]:
                    dur += f' {ins.duration[1]} mån'
            label = f'{ins.name} ({start} · {dur})'
            ttk.Checkbutton(
                grid, text=label, variable=var,
            ).grid(row=row, column=col, sticky='w', padx=(0, 20), pady=1)
        self._save_suggest_locked()

    def _lock_allman_pension(self):
        for name, var in self.suggest_lock_vars.items():
            if _is_allman_pension(name):
                var.set(True)

    def _lock_lifetime(self):
        base_name = self.suggest_base_var.get()
        base_tab = next(
            (t for t in self.app.tabs
             if t.parsed and t.parsed.plan_name == base_name),
            None,
        )
        if base_tab is None:
            return
        livet_ut = {ins.name for ins in base_tab.parsed.insurances
                    if ins.duration is None}
        for name, var in self.suggest_lock_vars.items():
            if name in livet_ut:
                var.set(True)

    def _lock_all(self, value):
        for var in self.suggest_lock_vars.values():
            var.set(value)

    def _save_suggest_locked(self):
        locked = [name for name, v in self.suggest_lock_vars.items()
                  if v.get()]
        try:
            state = self.app._read_state()
            state['suggest_locked_names'] = locked
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except OSError:
            pass

    def _update_suggest_end_year_hint(self):
        lbl = getattr(self, 'suggest_end_year_hint', None)
        if lbl is None:
            return
        try:
            end_year = int(self.suggest_end_year_var.get())
        except (ValueError, tk.TclError):
            end_year = None
        base_name = self.suggest_base_var.get()
        base_tab = next(
            (t for t in self.app.tabs
             if t.parsed and t.parsed.plan_name == base_name),
            None,
        )
        age_txt = ''
        if base_tab and base_tab.parsed and end_year:
            by = base_tab.parsed.birth_year
            if by:
                age = end_year - by
                age_txt = f'ålder {age} år vid slutår {end_year}   ·   '
        try:
            lbl.config(
                text=f'{age_txt}skattesatser hämtas från utgångsplanens '
                     f'breakpoints (skattesänkning året efter riktåldern '
                     f'fångas automatiskt)',
            )
        except tk.TclError:
            pass

    def _save_suggest_metric(self):
        try:
            state = self.app._read_state()
            state['suggest_metric'] = self.suggest_metric_var.get() or 'min'
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except OSError:
            pass

    def _save_suggest_balance(self):
        try:
            state = self.app._read_state()
            state['suggest_balance'] = int(self.suggest_balance_var.get())
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (ValueError, tk.TclError, OSError):
            pass

    def _save_suggest_base(self):
        try:
            state = self.app._read_state()
            state['suggest_base_name'] = self.suggest_base_var.get() or ''
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (tk.TclError, OSError):
            pass

    def _save_manual_base(self):
        try:
            state = self.app._read_state()
            state['manual_base_name'] = self.manual_base_var.get() or ''
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (tk.TclError, OSError):
            pass

    def _save_suggest_allman(self):
        try:
            state = self.app._read_state()
            state['suggest_allman_year'] = int(self.suggest_allman_year_var.get())
            state['suggest_allman_month'] = int(self.suggest_allman_month_var.get())
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (ValueError, tk.TclError, OSError):
            pass

    def _save_suggest_floor(self):
        try:
            state = self.app._read_state()
            state['suggest_floor'] = self.suggest_floor_var.get() or ''
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (tk.TclError, OSError):
            pass

    def _save_manual_configs(self, base_name):
        """Spara per-försäkring-configs (start/dur/livet) i state, nycklat
        per utgångsplan-namn så olika planer får egna sparade configs."""
        if not base_name or not self._manual_configs:
            return
        configs = []
        for c in self._manual_configs:
            try:
                sy = int(c['sy_var'].get())
                sm = int(c['sm_var'].get())
                dy = int(c['dy_var'].get())
                dm = int(c['dm_var'].get())
                livet = bool(c['livet_var'].get())
            except (ValueError, tk.TclError):
                continue
            configs.append({
                'name': c['name'],
                'sy': sy, 'sm': sm, 'dy': dy, 'dm': dm, 'livet': livet,
            })
        try:
            state = self.app._read_state()
            all_saved = state.get('manual_configs_by_base') or {}
            if not isinstance(all_saved, dict):
                all_saved = {}
            all_saved[base_name] = configs
            state['manual_configs_by_base'] = all_saved
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (tk.TclError, OSError):
            pass

    def _delete_manual_configs(self, base_name):
        """Ta bort sparad config för given utgångsplan ur state (om finns)."""
        if not base_name:
            return
        try:
            state = self.app._read_state()
            all_saved = state.get('manual_configs_by_base') or {}
            if isinstance(all_saved, dict) and base_name in all_saved:
                del all_saved[base_name]
                state['manual_configs_by_base'] = all_saved
                with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                    json.dump(state, f, indent=2)
        except (tk.TclError, OSError):
            pass

    def _load_manual_configs(self, base_name):
        """Läs sparade configs för given utgångsplan; returnerar dict {name: cfg}
        eller None om inget sparat finns."""
        try:
            state = self.app._read_state()
            all_saved = state.get('manual_configs_by_base') or {}
            saved = all_saved.get(base_name)
        except (tk.TclError, OSError):
            return None
        if not isinstance(saved, list):
            return None
        return {sc['name']: sc for sc in saved if isinstance(sc, dict)}

    def _save_manual_allman(self):
        try:
            state = self.app._read_state()
            state['manual_allman_year'] = int(self.manual_allman_year_var.get())
            state['manual_allman_month'] = int(self.manual_allman_month_var.get())
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (ValueError, tk.TclError, OSError):
            pass

    def _refresh_suggest_bases(self):
        combo = getattr(self, 'suggest_base_combo', None)
        if combo is None:
            return
        names = [
            t.parsed.plan_name for t in self.app.tabs
            if t.parsed is not None and t.parsed.plan_name
        ]
        cur = self.suggest_base_var.get()
        combo['values'] = names
        if names:
            if cur not in names:
                self.suggest_base_var.set(names[0])
        else:
            self.suggest_base_var.set('')

    def _run_suggest(self):
        if getattr(self, '_suggest_running', False):
            self._suggest_cancel = True
            return
        base_name = self.suggest_base_var.get()
        base_tab = next(
            (t for t in self.app.tabs
             if t.parsed and t.parsed.plan_name == base_name),
            None,
        )
        if base_tab is None or base_tab.parsed is None:
            self.suggest_status.config(
                text='Välj en utgångsplan.', foreground='#a00',
            )
            return
        sparande = self.app.get_sparande() or 0.0
        growth = self.app.get_growth_pct()
        growth_mode = self.app.get_growth_mode()
        brackets = self.app.get_brackets()
        try:
            end_year = int(self.suggest_end_year_var.get())
        except (tk.TclError, ValueError):
            end_year = None
        try:
            allman_min = (
                int(self.suggest_allman_year_var.get()),
                int(self.suggest_allman_month_var.get()),
            )
        except (tk.TclError, ValueError):
            allman_min = None
        kvar_idx = self.suggest_kvar_var.get()
        if kvar_idx not in (0, 1, 2):
            kvar_idx = 1
        metric_type = self.suggest_metric_var.get() or 'end'
        floor_txt = (self.suggest_floor_var.get() or '').replace(' ', '').replace('\xa0', '')
        try:
            min_kvar_floor = float(floor_txt) if floor_txt else None
        except ValueError:
            min_kvar_floor = None

        for w in list(self.suggest_body.winfo_children()):
            w.destroy()
        prog_frame = ttk.Frame(self.suggest_body)
        prog_frame.pack(fill='x', pady=8)
        prog_lbl = ttk.Label(prog_frame, text='Startar…', font=('TkDefaultFont', 9))
        prog_lbl.pack(anchor='w')
        self._suggest_running = True
        self._suggest_cancel = False
        self.suggest_run_btn.config(text='Avbryt')

        def progress(pass_i, ci, name, evals, best):
            def upd():
                try:
                    prog_lbl.config(
                        text=f'Pass {pass_i}  ·  {evals} beräkningar  ·  '
                             f'bäst så här långt: {best:,.0f} kr  ({name[:40]})',
                    )
                except tk.TclError:
                    pass
            self.top.after(0, upd)
            return not self._suggest_cancel

        import threading
        locked_names = {
            name for name, v in self.suggest_lock_vars.items() if v.get()
        }
        try:
            balance = int(self.suggest_balance_var.get()) / 100.0
        except (ValueError, tk.TclError):
            balance = 0.5
        balance = max(0.0, min(1.0, balance))

        def worker():
            try:
                result = optimize_plan_greedy(
                    base_tab.parsed, sparande, brackets, end_year,
                    growth, growth_mode,
                    allman_min_start=allman_min,
                    kvar_idx=kvar_idx,
                    metric_type=metric_type,
                    min_kvar_floor=min_kvar_floor,
                    locked_names=locked_names,
                    balance=balance,
                    progress_cb=progress,
                )
            except Exception as e:
                result = ('error', e)
            def done():
                self._suggest_running = False
                self._suggest_cancel = False
                self.suggest_run_btn.config(text='Föreslå plan')
                if isinstance(result, tuple) and result and result[0] == 'error':
                    self.suggest_status.config(
                        text=f'Fel: {result[1]}', foreground='#a00',
                    )
                    return
                synth_check = result[0] if isinstance(result, tuple) else None
                warn = ''
                if synth_check is not None and min_kvar_floor is not None:
                    tmp_calc = calculate_plan(
                        synth_check, sparande, brackets, end_year,
                        growth, growth_mode,
                    )
                    if tmp_calc.yearly:
                        attr = f'kvar_{kvar_idx + 1}'
                        min_val = min(getattr(y, attr) for y in tmp_calc.yearly)
                        if min_val < min_kvar_floor:
                            warn = (
                                f'  ⚠ Golvet {fmt_kr(min_kvar_floor)} kr '
                                f'kunde inte uppfyllas '
                                f'(lägsta i förslag: {fmt_kr(min_val)} kr)'
                            )
                self.suggest_status.config(
                    text=f'Klart.{warn}',
                    foreground='#a00' if warn else '#080',
                )
                try:
                    self._show_suggest_result(
                        base_tab, result, sparande, brackets, end_year,
                        growth, growth_mode, allman_min,
                        kvar_idx, metric_type,
                    )
                except Exception as e:
                    import traceback
                    tb = traceback.format_exc()
                    self.suggest_status.config(
                        text=f'Fel vid rendering: {e}', foreground='#a00',
                    )
                    try:
                        with open('suggest_debug.log', 'a', encoding='utf-8') as f:
                            f.write(tb + '\n')
                    except OSError:
                        pass
            self.top.after(0, done)

        threading.Thread(target=worker, daemon=True).start()

    def _show_suggest_result(self, base_tab, result, sparande, brackets,
                             end_year, growth, growth_mode, allman_min,
                             kvar_idx, metric_type):
        synth, configs, best_score, history = result
        self._suggest_last_result = {
            'base': base_tab.parsed.plan_name,
            'synth': synth,
            'configs': configs,
            'best_score': best_score,
            'history': history,
            'sparande': sparande,
            'end_year': end_year,
            'growth': growth,
            'allman_min': allman_min,
            'kvar_idx': kvar_idx,
            'metric_type': metric_type,
        }
        # Aktivera "Utgå från förslag"-knappen på manuell-fliken
        if hasattr(self, '_manual_use_suggest_btn'):
            try:
                self._manual_use_suggest_btn.configure(state='normal')
            except tk.TclError:
                pass
        for w in list(self.suggest_body.winfo_children()):
            w.destroy()
        base_calc = calculate_plan(
            base_tab.parsed, sparande, brackets, end_year, growth, growth_mode,
        )
        synth_calc = calculate_plan(
            synth, sparande, brackets, end_year, growth, growth_mode,
        )
        attr = f'kvar_{kvar_idx + 1}'
        kvar_label = KVAR_LABELS[kvar_idx] if kvar_idx < len(KVAR_LABELS) else f'Kvar #{kvar_idx+1}'
        base_end = getattr(base_calc.yearly[-1], attr) if base_calc.yearly else 0
        synth_end = getattr(synth_calc.yearly[-1], attr) if synth_calc.yearly else 0
        # Totalt månatligt underskott (mest meningsfullt för Match/Balanserad)
        def _sum_deficit(calc):
            return sum(-m.overskott_man for m in calc.monthly
                       if m.overskott_man is not None and m.overskott_man < 0)
        base_deficit = _sum_deficit(base_calc)
        synth_deficit = _sum_deficit(synth_calc)

        metric_label_map = {
            'end': 'slutvärde',
            'min': 'lägsta värde',
            'total': 'summa',
            'match': 'matcha utgifter',
            'balanced': 'balanserad',
        }
        metric_label = metric_label_map.get(metric_type, 'slutvärde')

        summary = ttk.Frame(self.suggest_body)
        summary.pack(fill='x', pady=(4, 4))
        header_txt = (f'Utgångsplan: {base_tab.parsed.plan_name}   ·   '
                      f'Optimerat för: {kvar_label} ({metric_label})')
        ttk.Label(
            summary, text=header_txt,
            font=('TkDefaultFont', 10, 'bold'),
        ).pack(anchor='w')

        if metric_type in ('match', 'balanced'):
            # Två rader: totalt underskott + slutvärde, med diff mot original
            def_diff = synth_deficit - base_deficit
            end_diff = synth_end - base_end
            ttk.Label(
                summary,
                text=f'Totalt underskott mot utgifter:   '
                     f'Original {fmt_kr(base_deficit)} kr   ·   '
                     f'Förslag {fmt_kr(synth_deficit)} kr   ·   '
                     f'Delta {fmt_kr(def_diff)} kr '
                     f'({"bättre" if def_diff < 0 else "sämre" if def_diff > 0 else "oförändrat"})',
                font=('TkDefaultFont', 10),
            ).pack(anchor='w')
            ttk.Label(
                summary,
                text=f'Slutvärde ({kvar_label}) vid {end_year or "slutet"}:   '
                     f'Original {fmt_kr(base_end)} kr   ·   '
                     f'Förslag {fmt_kr(synth_end)} kr   ·   '
                     f'Delta {fmt_kr(end_diff)} kr',
                font=('TkDefaultFont', 10),
            ).pack(anchor='w')
        else:
            # Räkna motsvarande metric-värde för originalplanen
            base_vals = [getattr(y, attr) for y in base_calc.yearly]
            if metric_type == 'end':
                base_metric = base_vals[-1] if base_vals else 0
            elif metric_type == 'min':
                base_metric = min(base_vals) if base_vals else 0
            elif metric_type == 'total':
                base_metric = sum(base_vals) if base_vals else 0
            else:
                base_metric = base_end
            ttk.Label(
                summary,
                text=f'Original {metric_label}: {fmt_kr(base_metric)} kr   ·   '
                     f'Förslag: {fmt_kr(best_score)} kr   ·   '
                     f'Delta: {fmt_kr(best_score - base_metric)} kr',
                font=('TkDefaultFont', 10),
            ).pack(anchor='w')

        btn_frame = ttk.Frame(self.suggest_body)
        btn_frame.pack(fill='x', pady=(0, 6))
        ttk.Button(
            btn_frame, text='Kopiera förslag till urklipp',
            command=self._copy_suggest_to_clipboard,
        ).pack(side='left')
        ttk.Button(
            btn_frame, text='Skapa som plan-flik i huvudfönstret',
            command=self._create_sim_plan_tab,
        ).pack(side='left', padx=(8, 0))

        base_years = [y.year for y in base_calc.yearly]
        base_vals = [getattr(y, attr) for y in base_calc.yearly]
        synth_years = [y.year for y in synth_calc.yearly]
        synth_vals = [getattr(y, attr) for y in synth_calc.yearly]
        fig = Figure(figsize=(9, 3.2), dpi=100)
        ax = fig.add_subplot(111)
        ax.plot(base_years, base_vals, color='#1f77b4', linewidth=1.6,
                marker='o', markersize=3, label=f'Original ({base_tab.parsed.plan_name})')
        ax.plot(synth_years, synth_vals, color='#2ca02c', linewidth=1.8,
                marker='o', markersize=3, label='Förslag')
        ax.axhline(0, color='#888', linewidth=0.8, linestyle='--')
        if synth_years:
            pre = synth_years[0] - 1
            ax.plot([pre], [sparande], 'k.', markersize=4)
            ax.annotate(f'Start: {fmt_kr(sparande)}', xy=(pre, sparande),
                        xytext=(4, 4), textcoords='offset points',
                        fontsize=8, color='#555')
        ax.set_xlabel('År')
        ax.set_ylabel(f'{kvar_label} (kr)')
        ax.set_title('Sparande kvar över tid')
        ax.grid(True, linestyle=':', alpha=0.5)
        ax.legend(loc='best', fontsize=8)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: fmt_kr(v)))
        fig.tight_layout()
        graph_frame = ttk.Frame(self.suggest_body)
        graph_frame.pack(fill='x', pady=(0, 6))
        canvas = FigureCanvasTkAgg(fig, master=graph_frame)
        canvas.get_tk_widget().pack(fill='x', expand=False)
        canvas.draw()

        cols = ('name', 'orig_start', 'orig_dur', 'new_start', 'new_dur', 'monthly', 'note')
        headers = {
            'name': 'Försäkring', 'orig_start': 'Original start',
            'orig_dur': 'Original längd', 'new_start': 'Ny start',
            'new_dur': 'Ny längd', 'monthly': 'Belopp/mån (approx)',
            'note': 'Not',
        }
        widths = {
            'name': 320, 'orig_start': 110, 'orig_dur': 110,
            'new_start': 110, 'new_dur': 110, 'monthly': 130, 'note': 200,
        }
        tree_frame = ttk.Frame(self.suggest_body)
        tree_frame.pack(fill='both', expand=True)
        tree = ttk.Treeview(tree_frame, columns=cols, show='headings', height=14)
        for c in cols:
            tree.heading(c, text=headers[c])
            tree.column(c, width=widths[c], anchor='center' if c != 'name' else 'w')
        for c in configs:
            orig = c['orig_ins']
            orig_start = f'{orig.start[0]}-{orig.start[1]:02d}' if orig.start else ''
            orig_dur = 'Livet ut' if orig.duration is None else (
                f'{orig.duration[0]} år' + (
                    f' {orig.duration[1]} mån' if orig.duration[1] else ''
                )
            )
            new_start = f'{c["start"][0]}-{c["start"][1]:02d}' if c['start'] else ''
            new_dur = 'Livet ut' if c['dur'] is None else (
                f'{c["dur"][0]} år' + (
                    f' {c["dur"][1]} mån' if c['dur'][1] else ''
                )
            )
            notes = []
            if (orig.start, orig.duration) != (c['start'], c['dur']):
                notes.append('ändrad')
            if _is_allman_pension(c['name']):
                notes.append('allmän')
            tree.insert('', 'end', values=(
                c['name'], orig_start, orig_dur,
                new_start, new_dur, fmt_kr(round(c['monthly'])),
                ', '.join(notes),
            ))
        vsb = ttk.Scrollbar(tree_frame, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side='left', fill='both', expand=True)
        vsb.pack(side='right', fill='y')

    def _copy_suggest_to_clipboard(self):
        info = getattr(self, '_suggest_last_result', None)
        if not info:
            return
        lines = []
        lines.append(f'Föreslagen plan (utgår från: {info["base"]})')
        allman = info.get('allman_min')
        if allman:
            lines.append(
                f'Allmän pension tidigast: {allman[0]}-{allman[1]:02d}'
            )
        lines.append(
            f'Slutår: {info.get("end_year", "")}   '
            f'Sparande: {fmt_kr(info.get("sparande", 0))} kr   '
            f'Tillväxt: {info.get("growth", 0)} %'
        )
        lines.append('')
        lines.append(f'{"Försäkring":<45} {"Start":<10} {"Längd":<12} {"Belopp/mån":>12}')
        lines.append('-' * 82)
        for c in info['configs']:
            new_start = f'{c["start"][0]}-{c["start"][1]:02d}' if c['start'] else ''
            new_dur = 'Livet ut' if c['dur'] is None else (
                f'{c["dur"][0]} år' + (
                    f' {c["dur"][1]} mån' if c['dur'][1] else ''
                )
            )
            note = ''
            orig = c['orig_ins']
            if (orig.start, orig.duration) != (c['start'], c['dur']):
                note = '  *'
            lines.append(
                f'{c["name"][:45]:<45} {new_start:<10} {new_dur:<12} '
                f'{fmt_kr(round(c["monthly"])):>12}{note}'
            )
        lines.append('')
        lines.append(f'Slutvärde (approx): {fmt_kr(info["best_score"])} kr')
        lines.append('* = ändrad från originalet')
        text = '\n'.join(lines)
        try:
            self.top.clipboard_clear()
            self.top.clipboard_append(text)
        except tk.TclError:
            pass
        self.suggest_status.config(
            text='Kopierat till urklipp.', foreground='#080',
        )

    def _create_sim_plan_tab(self):
        info = getattr(self, '_suggest_last_result', None)
        if not info:
            self.suggest_status.config(
                text='Kör Föreslå plan först.', foreground='#a00',
            )
            return
        current_base = self.suggest_base_var.get()
        if current_base and info.get('base') != current_base:
            self.suggest_status.config(
                text=f'Resultatet är för "{info.get("base")}", inte '
                     f'"{current_base}". Kör Föreslå plan igen.',
                foreground='#a00',
            )
            return
        source = info['base']
        new_name = f'SIM_FROM_{source}'
        existing_names = {
            t.parsed.plan_name for t in self.app.tabs
            if t.parsed is not None
        }
        final_name = new_name
        n = 2
        while final_name in existing_names:
            final_name = f'{new_name} #{n}'
            n += 1
        import copy
        synth = copy.deepcopy(info['synth'])
        synth.plan_name = final_name
        tab = self.app.add_tab(select=True)
        try:
            tab.apply_parsed(synth)
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            self.suggest_status.config(
                text=f'Fel: {e}', foreground='#a00',
            )
            try:
                with open('suggest_debug.log', 'a', encoding='utf-8') as f:
                    f.write(tb + '\n')
            except OSError:
                pass
            return
        self.suggest_status.config(
            text=f'Skapade fliken "{final_name}" i huvudfönstret.',
            foreground='#080',
        )
        # Uppdatera dropdown så nya planen är valbar direkt
        self._refresh_suggest_bases()

    # ================================================================
    # Planera manuellt-fliken
    # ================================================================
    def _build_manual_content(self, parent):
        """Bygg UI för manuell plan-planering."""
        # State
        self._manual_configs = []  # [{name, orig_ins, start_y_var, start_m_var, dur_y_var, dur_m_var, livet_var}]
        self._manual_debounce_id = None
        self._manual_last_synth = None

        # Kontroller överst
        ctrl = ttk.Frame(parent, padding=(8, 8, 8, 4))
        ctrl.pack(fill='x')
        ttk.Label(
            ctrl, text='Utgångsplan:',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=0, column=0, sticky='w', padx=(0, 6))
        saved_manual_base = ''
        try:
            saved_manual_base = self.app._read_state().get(
                'manual_base_name', '',
            ) or ''
        except (AttributeError, tk.TclError):
            saved_manual_base = ''
        self.manual_base_var = tk.StringVar(value=saved_manual_base)
        self.manual_base_combo = ttk.Combobox(
            ctrl, textvariable=self.manual_base_var,
            state='readonly', width=30,
        )
        self.manual_base_combo.grid(row=0, column=1, sticky='w')
        self.manual_base_var.trace_add(
            'write', lambda *_: (self._on_manual_base_changed(),
                                 self._save_manual_base()),
        )
        # Utgå från förslag-knapp: disabled tills Föreslå plan körts
        self._manual_use_suggest_btn = ttk.Button(
            ctrl, text='Utgå från förslag',
            command=self._manual_copy_from_suggest,
            state='disabled',
        )
        self._manual_use_suggest_btn.grid(
            row=0, column=2, sticky='w', padx=(6, 0),
        )
        # Skapa- och Nollställ-knapparna är bara aktiva när raderna avviker
        # från utgångsplanen (styrs av _update_manual_diff_indicator). Utan
        # avvikelse finns planen redan som flik och det finns inget att
        # nollställa.
        self._manual_create_btn = ttk.Button(
            ctrl, text='Skapa som plan-flik i huvudfönstret',
            command=self._manual_create_plan_tab,
            state='disabled',
        )
        self._manual_create_btn.grid(row=0, column=3, sticky='w', padx=(6, 0))
        self._manual_reset_btn = ttk.Button(
            ctrl, text='Nollställ till original',
            command=self._manual_reset_to_original,
            state='disabled',
        )
        self._manual_reset_btn.grid(row=0, column=4, sticky='w', padx=(6, 0))
        self.manual_diff_label = ttk.Label(
            ctrl, text='', foreground='#b35900',
            font=('TkDefaultFont', 9, 'bold'),
        )
        self.manual_diff_label.grid(row=0, column=5, sticky='w', padx=(10, 0))

        ttk.Label(
            ctrl, text='Allmän pension tidigast från (år-mån):',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=1, column=0, sticky='w', padx=(0, 6), pady=(6, 0))
        st_m = self._read_state_safe()
        try:
            my_saved = int(st_m.get('manual_allman_year', 2028) or 2028)
        except (ValueError, TypeError):
            my_saved = 2028
        try:
            mm_saved = int(st_m.get('manual_allman_month', 5) or 5)
        except (ValueError, TypeError):
            mm_saved = 5
        self.manual_allman_year_var = tk.IntVar(value=my_saved)
        self.manual_allman_month_var = tk.IntVar(value=mm_saved)
        self.manual_allman_year_var.trace_add(
            'write', lambda *_: self._save_manual_allman(),
        )
        self.manual_allman_month_var.trace_add(
            'write', lambda *_: self._save_manual_allman(),
        )
        allman_frame = ttk.Frame(ctrl)
        allman_frame.grid(row=1, column=1, sticky='w', pady=(6, 0), columnspan=3)
        ttk.Spinbox(
            allman_frame, textvariable=self.manual_allman_year_var,
            from_=2020, to=2040, width=6,
            command=self._schedule_manual_recalc,
        ).pack(side='left')
        ttk.Label(allman_frame, text='-').pack(side='left', padx=1)
        ttk.Spinbox(
            allman_frame, textvariable=self.manual_allman_month_var,
            from_=1, to=12, width=4, format='%02.0f',
            command=self._schedule_manual_recalc,
        ).pack(side='left')

        ttk.Label(
            ctrl, text='Kvar-strategi (för graf):',
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=2, column=0, sticky='w', padx=(0, 6), pady=(6, 0))
        kvar_frame = ttk.Frame(ctrl)
        kvar_frame.grid(row=2, column=1, sticky='w', pady=(6, 0), columnspan=3)
        for i, lbl in enumerate(KVAR_LABELS):
            ttk.Radiobutton(
                kvar_frame, text=lbl, variable=self.suggest_kvar_var, value=i,
                command=self._schedule_manual_recalc,
            ).pack(side='left', padx=(0 if i == 0 else 4, 0))

        # Två-kolumns layout: vänster = försäkrings-tabell, höger = grafer
        body = ttk.Frame(parent)
        body.pack(fill='both', expand=True, padx=8, pady=(4, 4))
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        left_wrap = ttk.LabelFrame(
            body, text=' Försäkringar (ändra start & längd) ',
            padding=(6, 4, 6, 6),
        )
        left_wrap.grid(row=0, column=0, sticky='nsw', padx=(0, 6))

        # Snapshot-slots (spara/återställ config, max 3 + auto-undo)
        self._manual_snapshots = {1: None, 2: None, 3: None, 'last': None}
        snap_bar = ttk.Frame(left_wrap)
        snap_bar.pack(fill='x', pady=(0, 4))
        ttk.Label(
            snap_bar, text='Snapshots:',
            font=('TkDefaultFont', 9, 'bold'),
        ).pack(side='left', padx=(0, 4))
        self._manual_snap_buttons = {}
        for slot in (1, 2, 3):
            btn = ttk.Button(
                snap_bar, text=f'Slot {slot}: tom', width=18,
                command=lambda s=slot: self._on_snapshot_slot_click(s),
            )
            btn.pack(side='left', padx=(0, 4))
            self._manual_snap_buttons[slot] = btn
        self._manual_undo_btn = ttk.Button(
            snap_bar, text='⏪ Ångra', width=10,
            command=self._undo_snapshot_restore,
        )
        self._manual_undo_btn.pack(side='left', padx=(6, 0))
        self._update_snapshot_buttons()

        # Scroll för försäkrings-tabellen (kan bli många rader)
        self.manual_ins_frame = ttk.Frame(left_wrap)
        self.manual_ins_frame.pack(fill='both', expand=True)

        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky='nsew')
        # grid-baserad layout så vi kan viktera raderna: info/status utan
        # weight, alla tre grafer får weight=1 så de delar tillgänglig höjd
        # och skalar när fönstret ändras.
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=0)  # info
        right.rowconfigure(1, weight=1)  # gantt
        right.rowconfigure(2, weight=1)  # kvar
        right.rowconfigure(3, weight=1)  # månadsinkomst
        right.rowconfigure(4, weight=0)  # pos-label
        right.rowconfigure(5, weight=0)  # status

        # Info-rad
        self.manual_info_var = tk.StringVar(value='Välj utgångsplan för att börja.')
        ttk.Label(
            right, textvariable=self.manual_info_var,
            font=('TkDefaultFont', 10, 'bold'),
        ).grid(row=0, column=0, sticky='ew', pady=(0, 4))

        # Gantt-graf (utbetalningsperioder per försäkring)
        self.manual_gantt_fig = Figure(figsize=(9, 3.8), dpi=100)
        self.manual_gantt_ax = self.manual_gantt_fig.add_subplot(111)
        self.manual_gantt_canvas = FigureCanvasTkAgg(
            self.manual_gantt_fig, master=right,
        )
        self.manual_gantt_canvas.get_tk_widget().grid(
            row=1, column=0, sticky='nsew',
        )
        # Vänsterklick på en stapel → fokusera motsvarande start-år-spinbox
        self.manual_gantt_canvas.mpl_connect(
            'button_press_event', self._on_manual_gantt_click,
        )
        # Högerklick → kontextmeny med val för övriga fält + Livet ut-toggle.
        self.manual_gantt_canvas.get_tk_widget().bind(
            '<Button-3>', self._on_manual_gantt_right_click,
        )

        # Kvar-graf
        self.manual_kvar_fig = Figure(figsize=(9, 3.4), dpi=100)
        self.manual_kvar_ax = self.manual_kvar_fig.add_subplot(111)
        self.manual_kvar_canvas = FigureCanvasTkAgg(
            self.manual_kvar_fig, master=right,
        )
        self.manual_kvar_canvas.get_tk_widget().grid(
            row=2, column=0, sticky='nsew', pady=(6, 0),
        )

        # Månadsinkomst-graf (netto per månad vs utgifter)
        self.manual_income_fig = Figure(figsize=(9, 3.4), dpi=100)
        self.manual_income_ax = self.manual_income_fig.add_subplot(111)
        self.manual_income_canvas = FigureCanvasTkAgg(
            self.manual_income_fig, master=right,
        )
        self.manual_income_canvas.get_tk_widget().grid(
            row=3, column=0, sticky='nsew', pady=(6, 0),
        )

        # Bind resize_event så vänstermarginalen räknas om när fönstret
        # ändrar storlek — annars åker y-labels utanför rutan vid smala
        # fönster (subplots_adjust:s fractions krymper med figure width).
        # ALLA tre grafer använder samma left_inches så x-axlarna alignas
        # lodrätt (år-tick-positionerna radas upp).
        for cvs, fig, top in (
            (self.manual_gantt_canvas, self.manual_gantt_fig, 0.90),
            (self.manual_kvar_canvas, self.manual_kvar_fig, 0.95),
            (self.manual_income_canvas, self.manual_income_fig, 0.90),
        ):
            def _make_handler(_fig, _top, _cvs):
                def _h(_evt):
                    self._apply_manual_fig_margins(
                        _fig, top=_top, bottom=0.17,
                    )
                    _cvs.draw_idle()
                return _h
            cvs.mpl_connect('resize_event', _make_handler(fig, top, cvs))

        # Position-läsare under sista grafen — visar år+månad vid muspekaren
        pos_row = ttk.Frame(right)
        pos_row.grid(row=4, column=0, sticky='ew', pady=(2, 0))
        self.manual_pos_label = ttk.Label(
            pos_row, text='', font=('TkDefaultFont', 9), foreground='#555',
            anchor='w',
        )
        self.manual_pos_label.pack(side='left', fill='x', expand=True)
        # Checkbox som togglar flytande popup-tooltip vid musen
        try:
            saved_tt = bool(self._read_state_safe().get(
                'manual_tooltip_enabled', False
            ))
        except Exception:
            saved_tt = False
        self.manual_tooltip_var = tk.BooleanVar(value=saved_tt)
        self.manual_tooltip_var.trace_add(
            'write', lambda *_: self._save_manual_tooltip(),
        )
        ttk.Checkbutton(
            pos_row, text='Visa som popup',
            variable=self.manual_tooltip_var,
        ).pack(side='right')
        self._manual_tooltip_win = None  # lazy-skapad Toplevel

        # Bind motion/leave på alla tre canvasar
        for cvs, ax in (
            (self.manual_gantt_canvas, self.manual_gantt_ax),
            (self.manual_kvar_canvas, self.manual_kvar_ax),
            (self.manual_income_canvas, self.manual_income_ax),
        ):
            cvs.mpl_connect(
                'motion_notify_event',
                lambda e: self._on_manual_graph_hover(e),
            )
            cvs.mpl_connect(
                'axes_leave_event',
                lambda e: self._on_manual_graph_leave(),
            )
            cvs.mpl_connect(
                'figure_leave_event',
                lambda e: self._on_manual_graph_leave(),
            )

        # Statusrad (Skapa-knappen ligger nu uppe bredvid Utgå-knappen)
        self.manual_status = ttk.Label(
            right, text='', font=('TkDefaultFont', 9), foreground='#555',
            anchor='w',
        )
        self.manual_status.grid(row=5, column=0, sticky='ew', pady=(4, 0))

    def _manual_year_ticks(self, x_lo, x_hi):
        """Ticks vid första året + var 5:e år (2030, 2035, ...). Första året
        utelämnas om det är för nära nästa 5-tal (< 2 år) för att undvika
        överlappande labels."""
        import math
        start = int(math.ceil(x_lo))
        end = int(math.floor(x_hi))
        if end < start:
            return []
        first_5 = start + (5 - start % 5) % 5  # nästa 5-tal >= start
        if first_5 > end:
            return [start]
        fives = list(range(first_5, end + 1, 5))
        if start not in fives and (first_5 - start) >= 2:
            return [start] + fives
        return fives

    def _on_manual_graph_hover(self, event):
        """Uppdatera position-label med år + månad vid muspekaren.
        Räknar också ålder om utgångsplan har birth_year, och om musen är
        över en Gantt-stapel visas också försäkringens namn."""
        if event.xdata is None:
            self.manual_pos_label.config(text='')
            return
        yr = int(event.xdata)
        frac = event.xdata - yr
        month = int(frac * 12) + 1
        if month < 1:
            month = 1
        if month > 12:
            month = 12
        # Ålder om vi känner födelseår
        age_txt = ''
        base = self._get_manual_base_tab()
        if base and base.parsed and base.parsed.birth_year:
            by = base.parsed.birth_year
            bm = base.parsed.birth_month or 1
            total_m = (yr - by) * 12 + (month - bm)
            if total_m >= 0:
                y_old = total_m // 12
                m_old = total_m % 12
                if m_old == 0:
                    age_txt = f'  ·  ålder {y_old} år'
                else:
                    age_txt = f'  ·  ålder {y_old} år, {m_old} mån'
        # Kontextberoende sista fält: försäkringsnamn (Gantt) eller Y-värde
        # (kvar/månadsinkomst)
        extra = ''
        if event.inaxes == self.manual_gantt_ax:
            cfg = self._manual_cfg_from_gantt_ydata(
                event.ydata, event.inaxes,
            )
            if cfg is not None:
                try:
                    sy = int(cfg['sy_var'].get())
                    sm = int(cfg['sm_var'].get())
                    start_s = f'{sy}-{sm:02d}'
                except (ValueError, tk.TclError):
                    start_s = '?'
                if cfg['livet_var'].get():
                    dur_s = 'Livet ut'
                else:
                    try:
                        dy = int(cfg['dy_var'].get())
                        dm = int(cfg['dm_var'].get())
                        dur_s = f'{dy} år'
                        if dm:
                            dur_s += f' {dm} mån'
                    except (ValueError, tk.TclError):
                        dur_s = '?'
                # Uppskattat totalt kapital (före skatt) från originalets amounts
                cap_kr_months, _ = _approx_capital_kr_months(cfg['orig_ins'])
                cap_s = f', ~{fmt_kr(cap_kr_months)} kr totalt före skatt'
                extra = f'  ·  {cfg["name"]} ({start_s}, {dur_s}{cap_s})'
        elif event.inaxes == self.manual_kvar_ax and event.ydata is not None:
            val = round(event.ydata / 1000) * 1000
            extra = f'  ·  {fmt_kr(val)} kr'
        elif event.inaxes == self.manual_income_ax and event.ydata is not None:
            val = round(event.ydata / 100) * 100
            extra = f'  ·  {fmt_kr(val)} kr/mån'
            # Diff netto - utgift för denna månad
            calc = getattr(self, '_manual_last_synth_calc', None)
            if calc:
                mrow = next(
                    (m for m in calc.monthly
                     if m.year == yr and m.month == month),
                    None,
                )
                if mrow is not None:
                    net = mrow.after_tax or 0
                    utg = mrow.utgifter or 0
                    diff = net - utg
                    sign = '+' if diff >= 0 else '−'
                    extra += (f'   (netto {fmt_kr(net)} − utg {fmt_kr(utg)} = '
                              f'{sign}{fmt_kr(abs(diff))})')
        text = f'{yr}-{month:02d}{age_txt}{extra}'
        self.manual_pos_label.config(text=text)
        # Om popup-tooltip är aktiverat: visa/flytta flytande fönster
        if self.manual_tooltip_var.get() and event.guiEvent is not None:
            try:
                x_root = event.guiEvent.x_root
                y_root = event.guiEvent.y_root
            except AttributeError:
                x_root = y_root = None
            if x_root is not None:
                self._show_manual_tooltip(text, x_root + 12, y_root + 12)
        else:
            self._hide_manual_tooltip()

    def _on_manual_graph_leave(self):
        self.manual_pos_label.config(text='')
        self._hide_manual_tooltip()

    def _show_manual_tooltip(self, text, x, y):
        tw = self._manual_tooltip_win
        if tw is None:
            tw = tk.Toplevel(self.top)
            tw.wm_overrideredirect(True)
            tw.configure(bg='#ffffe0', bd=1, relief='solid')
            lbl = ttk.Label(
                tw, text='', background='#ffffe0',
                font=('TkDefaultFont', 9),
                padding=(6, 3),
            )
            lbl.pack()
            tw._label = lbl
            self._manual_tooltip_win = tw
        try:
            tw._label.config(text=text)
            tw.geometry(f'+{x}+{y}')
            tw.deiconify()
            tw.lift()
        except tk.TclError:
            self._manual_tooltip_win = None

    def _hide_manual_tooltip(self):
        tw = self._manual_tooltip_win
        if tw is not None:
            try:
                tw.withdraw()
            except tk.TclError:
                self._manual_tooltip_win = None

    def _save_manual_tooltip(self):
        try:
            state = self.app._read_state()
            state['manual_tooltip_enabled'] = bool(self.manual_tooltip_var.get())
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except (tk.TclError, OSError):
            pass
        # Om användaren just stängde av: dölj eventuellt öppen tooltip
        if not self.manual_tooltip_var.get():
            self._hide_manual_tooltip()

    def _apply_manual_year_axis(self, ax, x_lo, x_hi):
        """Sätt major ticks = år-etiketter, minor ticks = varje år för grid."""
        ax.xaxis.set_major_locator(FixedLocator(self._manual_year_ticks(x_lo, x_hi)))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f'{int(v)}'))
        ax.xaxis.set_minor_locator(MultipleLocator(1))
        ax.tick_params(axis='x', labelsize=8, rotation=0)
        ax.grid(True, which='major', axis='x', linestyle=':', alpha=0.55)
        ax.grid(True, which='minor', axis='x', linestyle=':', alpha=0.25)

    def _apply_manual_fig_margins(
        self, fig, top=0.95, bottom=0.17, left_inches=0.95, right_inches=0.05,
    ):
        """Sätt fig-marginaler som fasta pixlar (via inches) istället för
        fractions, så att y-labels alltid får plats även när fönstret krymps.
        subplots_adjust:s left/right är fractions av figure width — vid smala
        fönster blir 0.07 för få pixlar och labels åker utanför rutan.
        left_inches=0.95 (~95 px vid 100 dpi) rymmer 'kr / mån'-ylabel,
        tick-siffror upp till '10 000 000' och en liten paddning."""
        w = fig.get_size_inches()[0]
        if w <= 0:
            return
        # Klampa så vi aldrig går över halva bredden (skulle bli konstigt)
        left = min(0.45, max(0.02, left_inches / w))
        right = max(0.5, min(0.999, 1.0 - right_inches / w))
        fig.subplots_adjust(left=left, right=right, top=top, bottom=bottom)

    def _capture_manual_snapshot(self):
        """Bygg en snapshot-dict från nuvarande spinbox-värden per försäkring.
        Returnerar (timestamp_str, list_of_configs) eller None om inga rader."""
        if not self._manual_configs:
            return None
        import datetime
        configs = []
        for c in self._manual_configs:
            try:
                sy = int(c['sy_var'].get())
                sm = int(c['sm_var'].get())
                dy = int(c['dy_var'].get())
                dm = int(c['dm_var'].get())
                livet = bool(c['livet_var'].get())
            except (ValueError, tk.TclError):
                sy = c['orig_ins'].start[0] if c['orig_ins'].start else 2027
                sm = c['orig_ins'].start[1] if c['orig_ins'].start else 1
                dur = c['orig_ins'].duration or (5, 0)
                dy, dm = dur
                livet = c['orig_ins'].duration is None
            configs.append({
                'name': c['name'],
                'sy': sy, 'sm': sm, 'dy': dy, 'dm': dm, 'livet': livet,
            })
        ts = datetime.datetime.now().strftime('%H:%M')
        return {'ts': ts, 'configs': configs}

    def _apply_manual_snapshot(self, snap):
        """Sätt spinbox-värden från en snapshot. Matchar på försäkringsnamn."""
        if not snap:
            return
        by_name = {sc['name']: sc for sc in snap['configs']}
        for c in self._manual_configs:
            sc = by_name.get(c['name'])
            if sc is None:
                continue
            try:
                c['livet_var'].set(sc['livet'])
                c['sy_var'].set(sc['sy'])
                c['sm_var'].set(sc['sm'])
                c['dy_var'].set(sc['dy'])
                c['dm_var'].set(sc['dm'])
            except tk.TclError:
                pass
        self._schedule_manual_recalc()

    def _update_snapshot_buttons(self):
        """Uppdatera slot-knapparnas etiketter + undo-knappens state."""
        for slot in (1, 2, 3):
            btn = self._manual_snap_buttons.get(slot)
            if btn is None:
                continue
            snap = self._manual_snapshots.get(slot)
            if snap is None:
                btn.config(text=f'Slot {slot}: tom')
            else:
                btn.config(text=f'Slot {slot}: {snap["ts"]}')
        try:
            last = self._manual_snapshots.get('last')
            self._manual_undo_btn.state(
                ['!disabled'] if last is not None else ['disabled']
            )
        except tk.TclError:
            pass

    def _on_snapshot_slot_click(self, slot):
        """Klick på slot-knapp. Tom → spara direkt. Fylld → visa meny."""
        snap = self._manual_snapshots.get(slot)
        if snap is None:
            new = self._capture_manual_snapshot()
            if new is None:
                return
            self._manual_snapshots[slot] = new
            self._update_snapshot_buttons()
            self.manual_status.config(
                text=f'Sparade till Slot {slot} ({new["ts"]}).',
                foreground='#080',
            )
            return
        # Fylld — visa meny
        btn = self._manual_snap_buttons[slot]
        menu = tk.Menu(self.top, tearoff=False)
        menu.add_command(
            label=f'Slot {slot}: {snap["ts"]}',
            state='disabled',
        )
        menu.add_separator()
        menu.add_command(
            label='Återställ',
            command=lambda s=slot: self._restore_snapshot(s),
        )
        menu.add_command(
            label='Skriv över',
            command=lambda s=slot: self._overwrite_snapshot(s),
        )
        menu.add_command(
            label='Rensa',
            command=lambda s=slot: self._clear_snapshot(s),
        )
        try:
            x = btn.winfo_rootx()
            y = btn.winfo_rooty() + btn.winfo_height()
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _restore_snapshot(self, slot):
        snap = self._manual_snapshots.get(slot)
        if snap is None:
            return
        # Spara nuvarande config som "last" så användaren kan ångra
        current = self._capture_manual_snapshot()
        if current is not None:
            self._manual_snapshots['last'] = current
        self._apply_manual_snapshot(snap)
        self._update_snapshot_buttons()
        self.manual_status.config(
            text=f'Återställde från Slot {slot} ({snap["ts"]}). '
                 f'Ångra med ⏪.',
            foreground='#080',
        )

    def _overwrite_snapshot(self, slot):
        new = self._capture_manual_snapshot()
        if new is None:
            return
        self._manual_snapshots[slot] = new
        self._update_snapshot_buttons()
        self.manual_status.config(
            text=f'Skrev över Slot {slot} ({new["ts"]}).',
            foreground='#080',
        )

    def _clear_snapshot(self, slot):
        self._manual_snapshots[slot] = None
        self._update_snapshot_buttons()
        self.manual_status.config(
            text=f'Rensade Slot {slot}.', foreground='#555',
        )

    def _undo_snapshot_restore(self):
        last = self._manual_snapshots.get('last')
        if last is None:
            return
        # Spara nuvarande som ny 'last' så användaren kan ångra ångrandet
        current = self._capture_manual_snapshot()
        self._apply_manual_snapshot(last)
        self._manual_snapshots['last'] = current
        self.manual_status.config(
            text=f'Ångrade återställning (åter till {last["ts"]}).',
            foreground='#080',
        )

    def _manual_colors(self):
        """Delad färgpalett för Gantt-staplar och tabell-swatches."""
        return [
            '#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd',
            '#8c564b', '#e377c2', '#7f7f7f', '#bcbd22', '#17becf',
            '#4682b4', '#daa520',
        ]

    def _on_manual_gantt_click(self, event):
        """Vänsterklick på en stapel → fokusera motsvarande start-år-spinbox
        i tabellen. Sekundärknappen hanteras separat via tk-bindning."""
        if event.button != 1:
            return
        cfg = self._manual_cfg_from_gantt_ydata(event.ydata, event.inaxes)
        if cfg is None:
            return
        try:
            cfg['sy_sb'].focus_set()
            cfg['sy_sb'].selection_range(0, 'end')
        except (tk.TclError, KeyError):
            pass

    def _manual_cfg_from_gantt_ydata(self, ydata, inaxes=None):
        """Hjälpare: konvertera y-data-koord till en config-dict (eller None)."""
        if inaxes is not None and inaxes != self.manual_gantt_ax:
            return None
        if ydata is None:
            return None
        n = len(self._manual_configs)
        if n == 0:
            return None
        y_idx = int(round(ydata))
        if y_idx < 0 or y_idx >= n:
            return None
        cfg_idx = n - 1 - y_idx
        return self._manual_configs[cfg_idx]

    def _on_manual_gantt_right_click(self, event):
        """Högerklick → kontextmeny med val för start (år/mån), längd
        (år/mån om ej Livet ut) samt toggla Livet ut för icke-låsta."""
        # Konvertera tk-widget-pixlar till matplotlib data-koord.
        canvas_widget = self.manual_gantt_canvas.get_tk_widget()
        canvas_h = canvas_widget.winfo_height()
        try:
            # Matplotlib har y från botten; tk från toppen — invertera
            x_data, y_data = self.manual_gantt_ax.transData.inverted().transform(
                (event.x, canvas_h - event.y)
            )
        except Exception:
            return
        cfg = self._manual_cfg_from_gantt_ydata(y_data)
        if cfg is None:
            return

        menu = tk.Menu(self.top, tearoff=False)
        menu.add_command(label=f'{cfg["name"]}', state='disabled')

        # Start-sektion
        menu.add_separator()
        menu.add_command(
            label='Fokusera start-år',
            command=lambda c=cfg: self._manual_focus_widget(c, 'sy_sb'),
        )
        menu.add_command(
            label='Fokusera start-månad',
            command=lambda c=cfg: self._manual_focus_widget(c, 'sm_sb'),
        )
        # Längd-sektion (bara om ej Livet ut)
        is_livet = cfg['livet_var'].get()
        if not is_livet:
            menu.add_separator()
            menu.add_command(
                label='Fokusera längd-år',
                command=lambda c=cfg: self._manual_focus_widget(c, 'dy_sb'),
            )
            menu.add_command(
                label='Fokusera längd-månad',
                command=lambda c=cfg: self._manual_focus_widget(c, 'dm_sb'),
            )
        # Livet ut-toggle (bara för icke-allmän — allmän är tvingad Livet ut)
        if not cfg['is_allman']:
            menu.add_separator()
            if is_livet:
                menu.add_command(
                    label='Ta bort Livet ut (sätt fast längd)',
                    command=lambda c=cfg: c['livet_var'].set(False),
                )
            else:
                menu.add_command(
                    label='Sätt Livet ut',
                    command=lambda c=cfg: c['livet_var'].set(True),
                )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return 'break'

    def _manual_focus_widget(self, cfg, key):
        try:
            wgt = cfg.get(key)
            if wgt is not None:
                wgt.focus_set()
                try:
                    wgt.selection_range(0, 'end')
                except tk.TclError:
                    pass
        except tk.TclError:
            pass

    def _on_manual_base_changed(self):
        """Ny utgångsplan vald — bygg försäkrings-tabellen från originalet
        och auto-fyll Allmän-pension-tidigast baserat på personens riktålder."""
        base = self._get_manual_base_tab()
        if base is None or base.parsed is None:
            for w in list(self.manual_ins_frame.winfo_children()):
                w.destroy()
            self._manual_configs = []
            self._update_manual_diff_indicator(())
            self.manual_info_var.set('Välj utgångsplan för att börja.')
            self._draw_manual_graphs()
            return
        # Auto-fyll Allmän pension tidigast från riktålder (- 3 år)
        earliest = _earliest_allman_from_birth(
            base.parsed.birth_year, base.parsed.birth_month,
        )
        if earliest is not None:
            try:
                self.manual_allman_year_var.set(earliest[0])
                self.manual_allman_month_var.set(earliest[1])
            except tk.TclError:
                pass
        self._build_manual_ins_rows(base.parsed)
        # Applicera sparade configs för denna utgångsplan (om det finns)
        saved = self._load_manual_configs(base.parsed.plan_name)
        if saved:
            for c in self._manual_configs:
                sc = saved.get(c['name'])
                if sc is None:
                    continue
                try:
                    c['livet_var'].set(bool(sc.get('livet', False)))
                    c['sy_var'].set(int(sc.get('sy', c['sy_var'].get())))
                    c['sm_var'].set(int(sc.get('sm', c['sm_var'].get())))
                    c['dy_var'].set(int(sc.get('dy', c['dy_var'].get())))
                    c['dm_var'].set(int(sc.get('dm', c['dm_var'].get())))
                except (ValueError, tk.TclError):
                    pass
        self._schedule_manual_recalc()

    def _manual_reset_to_original(self):
        """Nollställ raderna till originalvärdena och rensa sparad config
        för denna utgångsplan. Efter recalc sparas de nya (=original)
        värdena så nästa gång planen öppnas visas Manuell = Original."""
        base = self._get_manual_base_tab()
        if base is None or base.parsed is None:
            return
        self._delete_manual_configs(base.parsed.plan_name)
        # Bygg om raderna färskt från originalet
        self._build_manual_ins_rows(base.parsed)
        self._schedule_manual_recalc()
        # Rensa ev. kvarliggande status-text (t.ex. "Kopierat från Föreslå")
        try:
            self.manual_status.config(text='', foreground='#555')
        except tk.TclError:
            pass

    def _get_manual_base_tab(self):
        name = self.manual_base_var.get()
        return next(
            (t for t in self.app.tabs
             if t.parsed and t.parsed.plan_name == name),
            None,
        )

    def _refresh_manual_bases(self):
        """Uppdatera manuellt-flikens utgångsplan-dropdown."""
        combo = getattr(self, 'manual_base_combo', None)
        if combo is None:
            return
        names = [
            t.parsed.plan_name for t in self.app.tabs
            if t.parsed is not None and t.parsed.plan_name
        ]
        cur = self.manual_base_var.get()
        combo['values'] = names
        if names:
            if cur not in names:
                self.manual_base_var.set(names[0])
        else:
            self.manual_base_var.set('')

    def _build_manual_ins_rows(self, parsed):
        """Rensa och bygg om försäkrings-tabellen med spinboxar per försäkring."""
        for w in list(self.manual_ins_frame.winfo_children()):
            w.destroy()
        # Header — kolumn 0 tom för färg-swatchen, försäkringsnamn på kolumn 1
        hdr = ttk.Frame(self.manual_ins_frame)
        hdr.pack(fill='x', pady=(0, 3))
        ttk.Label(hdr, text='', width=2).grid(row=0, column=0)
        ttk.Label(hdr, text='Försäkring',
                  font=('TkDefaultFont', 9, 'bold'), width=32).grid(row=0, column=1, sticky='w')
        ttk.Label(hdr, text='Start (år-mån)',
                  font=('TkDefaultFont', 9, 'bold')).grid(row=0, column=2, padx=(4, 0), sticky='w')
        ttk.Label(hdr, text='Längd (om ej Livet ut)',
                  font=('TkDefaultFont', 9, 'bold')).grid(row=0, column=3, padx=(8, 0), sticky='w')
        ttk.Label(hdr, text='Livet ut',
                  font=('TkDefaultFont', 9, 'bold')).grid(row=0, column=4, padx=(10, 0), sticky='w')

        self._manual_configs = []
        try:
            allman_min = (
                int(self.manual_allman_year_var.get()),
                int(self.manual_allman_month_var.get()),
            )
        except (ValueError, tk.TclError):
            allman_min = (2028, 5)

        palette = self._manual_colors()
        for i, ins in enumerate(parsed.insurances):
            row = ttk.Frame(self.manual_ins_frame)
            row.pack(fill='x', pady=1)
            is_allman = _is_allman_pension(ins.name)

            # Färg-swatch (samma färg som stapeln i Gantt)
            color = palette[i % len(palette)]
            tk.Label(
                row, text='  ', bg=color, width=2,
                relief='solid', borderwidth=1,
            ).grid(row=0, column=0, padx=(0, 4))

            name_lbl = ttk.Label(row, text=ins.name, width=32)
            name_lbl.grid(row=0, column=1, sticky='w')

            # Start: år + månad i egen sub-frame så båda spinboxar syns.
            # Behåll originalets start oförändrat (även om det bryter mot
            # allmän-pension-constraint) — annars räknas försäkringen som
            # "ändrad" och approximation används trots att inget ändrats.
            start = ins.start or (2027, 1)
            # Allmän pension: kläm upp till allmän-min om orig är tidigare
            # (regeln får inte brytas ens av originalet i manuell planering)
            if is_allman and allman_min and start < allman_min:
                start = allman_min
            sy_var = tk.IntVar(value=start[0])
            sm_var = tk.IntVar(value=start[1])
            start_frame = ttk.Frame(row)
            start_frame.grid(row=0, column=2, padx=(4, 0), sticky='w')
            sy_sb = ttk.Spinbox(
                start_frame, textvariable=sy_var, from_=2020, to=2050, width=6,
                command=self._schedule_manual_recalc,
            )
            sy_sb.pack(side='left')
            ttk.Label(start_frame, text='-').pack(side='left', padx=1)
            sm_sb = ttk.Spinbox(
                start_frame, textvariable=sm_var, from_=1, to=12, width=4,
                format='%02.0f',
                command=self._schedule_manual_recalc,
            )
            sm_sb.pack(side='left')
            sy_var.trace_add('write', lambda *_: self._schedule_manual_recalc())
            sm_var.trace_add('write', lambda *_: self._schedule_manual_recalc())
            # Backup-events: trace fires ibland inte förrän focus lämnar fältet
            for wgt in (sy_sb, sm_sb):
                wgt.bind('<KeyRelease>',
                         lambda e: self._schedule_manual_recalc())
                wgt.bind('<FocusOut>',
                         lambda e: self._schedule_manual_recalc())
                wgt.bind('<Return>',
                         lambda e: self._schedule_manual_recalc())

            # Längd: år + månad i egen sub-frame
            dur = ins.duration if ins.duration else (5, 0)
            livet_default = ins.duration is None
            dy_var = tk.IntVar(value=dur[0])
            dm_var = tk.IntVar(value=dur[1])
            livet_var = tk.BooleanVar(value=livet_default)
            dur_frame = ttk.Frame(row)
            dur_frame.grid(row=0, column=3, padx=(8, 0), sticky='w')
            dy_sb = ttk.Spinbox(
                dur_frame, textvariable=dy_var, from_=0, to=40, width=4,
                command=self._schedule_manual_recalc,
            )
            dy_sb.pack(side='left')
            ttk.Label(dur_frame, text='år').pack(side='left', padx=(2, 4))
            dm_sb = ttk.Spinbox(
                dur_frame, textvariable=dm_var, from_=0, to=11, width=4,
                command=self._schedule_manual_recalc,
            )
            dm_sb.pack(side='left')
            ttk.Label(dur_frame, text='mån').pack(side='left', padx=(2, 0))
            dy_var.trace_add('write', lambda *_: self._schedule_manual_recalc())
            dm_var.trace_add('write', lambda *_: self._schedule_manual_recalc())
            for wgt in (dy_sb, dm_sb):
                wgt.bind('<KeyRelease>',
                         lambda e: self._schedule_manual_recalc())
                wgt.bind('<FocusOut>',
                         lambda e: self._schedule_manual_recalc())
                wgt.bind('<Return>',
                         lambda e: self._schedule_manual_recalc())

            livet_cb = ttk.Checkbutton(
                row, variable=livet_var,
                command=self._schedule_manual_recalc,
            )
            livet_cb.grid(row=0, column=4, padx=(10, 0), sticky='w')

            def _update_dur_state(*_, dy=dy_sb, dm=dm_sb, lv=livet_var):
                try:
                    if lv.get():
                        dy.state(['disabled'])
                        dm.state(['disabled'])
                    else:
                        dy.state(['!disabled'])
                        dm.state(['!disabled'])
                except tk.TclError:
                    pass

            livet_var.trace_add(
                'write',
                lambda *_, upd=_update_dur_state: (upd(), self._schedule_manual_recalc()),
            )
            _update_dur_state()  # sätt initialt tillstånd

            # Constraints för allmän pension: Livet ut tvingas
            if is_allman:
                livet_var.set(True)
                try:
                    livet_cb.state(['disabled'])
                except tk.TclError:
                    pass

            self._manual_configs.append({
                'name': ins.name,
                'orig_ins': ins,
                'sy_var': sy_var, 'sm_var': sm_var,
                'dy_var': dy_var, 'dm_var': dm_var,
                'livet_var': livet_var,
                'is_allman': is_allman,
                'sy_sb': sy_sb, 'sm_sb': sm_sb,
                'dy_sb': dy_sb, 'dm_sb': dm_sb,
                'name_lbl': name_lbl,
            })

    def _update_manual_diff_indicator(self, changed_names):
        """Visa om det manuella förslaget avviker från utgångsplanen.
        changed_names = namn på försäkringar vars start/längd skiljer sig
        från originalet. Avvikande rader färgas, en text visas bredvid
        'Nollställ till original', och knapparna 'Nollställ till original'
        och 'Skapa som plan-flik i huvudfönstret' är bara aktiva vid
        avvikelse."""
        changed = set(changed_names or ())
        for c in self._manual_configs:
            lbl = c.get('name_lbl')
            if lbl is None:
                continue
            try:
                lbl.configure(
                    foreground='#b35900' if c['name'] in changed else '',
                )
            except tk.TclError:
                pass
        n = len(changed)
        if n == 0:
            text = ''
        elif n == 1:
            text = '● Avviker från utgångsplanen (1 försäkring ändrad)'
        else:
            text = f'● Avviker från utgångsplanen ({n} försäkringar ändrade)'
        try:
            self.manual_diff_label.configure(text=text)
            btn_state = ['!disabled'] if n else ['disabled']
            self._manual_reset_btn.state(btn_state)
            self._manual_create_btn.state(btn_state)
        except (AttributeError, tk.TclError):
            pass

    def _schedule_manual_recalc(self, *_):
        """Debounced omräkning så snabba spinbox-ändringar inte hackar."""
        if self._manual_debounce_id is not None:
            try:
                self.top.after_cancel(self._manual_debounce_id)
            except tk.TclError:
                pass
        self._manual_debounce_id = self.top.after(150, self._recalc_manual)

    def _recalc_manual(self):
        self._manual_debounce_id = None
        base = self._get_manual_base_tab()
        if base is None or base.parsed is None or not self._manual_configs:
            self._update_manual_diff_indicator(())
            self._draw_manual_graphs()
            return
        try:
            allman_min = (
                int(self.manual_allman_year_var.get()),
                int(self.manual_allman_month_var.get()),
            )
        except (ValueError, tk.TclError):
            allman_min = None

        configs = []
        changed_names = []
        for c in self._manual_configs:
            # Kläm start-månad till 1-12 och start-år till rimligt spann
            try:
                sy = int(c['sy_var'].get())
                sm = int(c['sm_var'].get())
            except (ValueError, tk.TclError):
                sy, sm = c['orig_ins'].start or (2027, 1)
            sy = max(2020, min(2050, sy))
            sm_clamped = max(1, min(12, sm))
            if sm != sm_clamped:
                try:
                    c['sm_var'].set(sm_clamped)
                except tk.TclError:
                    pass
            start = (sy, sm_clamped)
            # Kläm allmän pension till allman_min (regeln får inte brytas)
            if c['is_allman'] and allman_min and start < allman_min:
                start = allman_min
                try:
                    c['sy_var'].set(start[0])
                    c['sm_var'].set(start[1])
                except tk.TclError:
                    pass
            if c['livet_var'].get():
                dur = None
            else:
                # Kläm längd-år 0-40, längd-mån 0-11
                try:
                    dy = int(c['dy_var'].get())
                    dm = int(c['dm_var'].get())
                except (ValueError, tk.TclError):
                    dy, dm = c['orig_ins'].duration or (5, 0)
                dy_clamped = max(0, min(40, dy))
                dm_clamped = max(0, min(11, dm))
                if dy != dy_clamped:
                    try:
                        c['dy_var'].set(dy_clamped)
                    except tk.TclError:
                        pass
                if dm != dm_clamped:
                    try:
                        c['dm_var'].set(dm_clamped)
                    except tk.TclError:
                        pass
                dur = (dy_clamped, dm_clamped)
                if dur[0] == 0 and dur[1] == 0:
                    dur = (5, 0)  # 0 tid meningslöst, ge minst 5 år
            growth = self.app.get_growth_pct() or 0.0
            monthly = _monthly_from_new_config(
                c['orig_ins'], start, dur, growth,
            )
            # Oförändrat = använd originalets faktiska amounts_before_tax
            # per bp-datum istället för approximerat konstant snitt. Det
            # ger exakt match mot originalplanen om inget ändrats.
            unchanged = (
                start == c['orig_ins'].start
                and dur == c['orig_ins'].duration
            )
            if not unchanged:
                changed_names.append(c['name'])
            configs.append({
                'name': c['name'],
                'orig_ins': c['orig_ins'],
                'start': start,
                'dur': dur,
                'monthly': monthly,
                'use_original_amounts': unchanged,
            })

        synth = _synth_optimized_plan(configs, base.parsed)
        synth.plan_name = f'MAN ({base.parsed.plan_name})'
        self._manual_last_synth = synth
        self._update_manual_diff_indicator(changed_names)
        self._draw_manual_graphs()
        # Spara configs i state så de överlever fönster-stängning.
        # Sparade per utgångsplan-namn så olika planer har egna configs.
        self._save_manual_configs(base.parsed.plan_name)

    def _draw_manual_graphs(self):
        """Rita Gantt-graf över utbetalningsperioder och kvar-graf."""
        # ---- Gantt ----
        ax = self.manual_gantt_ax
        ax.clear()
        cfgs = self._manual_configs
        if not cfgs:
            ax.text(0.5, 0.5, 'Ingen data', ha='center', va='center',
                    transform=ax.transAxes, fontsize=10, color='#888')
            ax.set_xticks([])
            ax.set_yticks([])
            self.manual_gantt_canvas.draw_idle()
            self.manual_kvar_ax.clear()
            self.manual_kvar_canvas.draw_idle()
            self.manual_income_ax.clear()
            self.manual_income_canvas.draw_idle()
            return

        # end_display = max(slutår-spinbox, birth+calc.END_AGE) så grafen alltid sträcker
        # sig till slutet av planen ("Räkna till ålder") även om optimerings-slutåret är
        # kortare
        end_display = 2050
        try:
            end_display = int(self.suggest_end_year_var.get())
        except (ValueError, tk.TclError):
            pass
        base_tab = self._get_manual_base_tab()
        if base_tab and base_tab.parsed and base_tab.parsed.birth_year:
            end_display = max(end_display, base_tab.parsed.birth_year + calc.END_AGE)
        colors = self._manual_colors()
        n = len(cfgs)
        for i, c in enumerate(cfgs):
            try:
                sy = int(c['sy_var'].get())
                sm = int(c['sm_var'].get())
            except (ValueError, tk.TclError):
                continue
            start_frac = sy + (sm - 1) / 12.0
            if c['livet_var'].get():
                end_frac = end_display + 1
                arrow = True
            else:
                try:
                    dy = int(c['dy_var'].get())
                    dm = int(c['dm_var'].get())
                except (ValueError, tk.TclError):
                    dy, dm = 5, 0
                end_frac = start_frac + dy + dm / 12.0
                arrow = False
            color = colors[i % len(colors)]
            # y = n-1-i så första försäkringen (i tabellen) hamnar överst
            y = n - 1 - i
            # bar-höjd = 0.7 av rad-avståndet (matplotlib gör redan
            # proportionell skalning av barh när axes-höjden ändras)
            ax.barh(y, end_frac - start_frac, left=start_frac,
                    height=0.7, color=color, edgecolor='#333',
                    linewidth=0.5)
            if arrow:
                ax.annotate('→', xy=(end_frac - 0.5, y), ha='right', va='center',
                            fontsize=12, color=color)
        ax.set_yticks([])
        ax.set_yticklabels([])
        ax.set_ylim(-0.6, n - 0.4)
        # Delad x-range för alla tre grafer så åren alignas lodrätt.
        # Start = tidigaste start bland configs - 0.3 så första stapeln
        # inte klistrar mot vänster kant. End = end_display + 0.5.
        starts = []
        for c in cfgs:
            try:
                sy = int(c['sy_var'].get()); sm = int(c['sm_var'].get())
                starts.append(sy + (sm - 1) / 12.0)
            except (ValueError, tk.TclError):
                pass
        # -1.3 (inte -0.3) så pre_year (år före första utbetalning) ryms i
        # kvar-grafens startpunkt (ursprungssparande visas där)
        x_lo = (min(starts) if starts else 2027) - 1.3
        x_hi = end_display + 0.5
        self._manual_shared_xlim = (x_lo, x_hi)
        ax.set_xlim(x_lo, x_hi)
        ax.set_xlabel('År')
        ax.set_title('Utbetalningsperioder')
        self._apply_manual_year_axis(ax, x_lo, x_hi)
        # Trängre marginaler så graferna får mer plats. Samma left_inches
        # för alla tre grafer så deras x-axlar alignas lodrätt.
        self._apply_manual_fig_margins(
            self.manual_gantt_fig, top=0.90, bottom=0.17,
        )
        self.manual_gantt_canvas.draw_idle()

        # ---- Kvar-graf ----
        base = self._get_manual_base_tab()
        synth = self._manual_last_synth
        if base is None or synth is None:
            self.manual_kvar_ax.clear()
            self.manual_kvar_canvas.draw_idle()
            self.manual_income_ax.clear()
            self.manual_income_canvas.draw_idle()
            return
        sparande = self.app.get_sparande() or 0.0
        brackets = self.app.get_brackets() or []
        growth = self.app.get_growth_pct() or 0.0
        growth_mode = self.app.get_growth_mode()
        try:
            end_year = int(self.suggest_end_year_var.get())
        except (ValueError, tk.TclError):
            end_year = None
        # Räkna hela vägen till planens slut (calc.END_AGE) för graferna även om
        # optimerings-slutåret är kortare — annars slutar kurvorna för
        # tidigt medan x-axeln sträcker sig längre
        graph_end = end_year
        if base.parsed and base.parsed.birth_year:
            plan_end = base.parsed.birth_year + calc.END_AGE
            if graph_end is None or plan_end > graph_end:
                graph_end = plan_end
        try:
            base_calc = calculate_plan(base.parsed, sparande, brackets,
                                       graph_end, growth, growth_mode)
            synth_calc = calculate_plan(synth, sparande, brackets,
                                        graph_end, growth, growth_mode)
        except Exception:
            return
        # Spara för hover-lookup (månadsinkomst-graf visar diff netto vs utg)
        self._manual_last_synth_calc = synth_calc
        kvar_idx = self.suggest_kvar_var.get()
        if kvar_idx not in (0, 1, 2):
            kvar_idx = 1
        attr = f'kvar_{kvar_idx + 1}'
        kvar_label = KVAR_LABELS[kvar_idx]
        b_years = [y.year for y in base_calc.yearly]
        b_vals = [getattr(y, attr) for y in base_calc.yearly]
        s_years = [y.year for y in synth_calc.yearly]
        s_vals = [getattr(y, attr) for y in synth_calc.yearly]
        # Prepend startpunkt vid pre_year (år före första kalkyleråret) med
        # ursprungssparandet — samma stil som huvudfönstret/jämför planer
        if b_years:
            pre_b = b_years[0] - 1
            b_years = [pre_b] + b_years
            b_vals = [sparande] + b_vals
        if s_years:
            pre_s = s_years[0] - 1
            s_years = [pre_s] + s_years
            s_vals = [sparande] + s_vals
        ax2 = self.manual_kvar_ax
        ax2.clear()
        ax2.plot(b_years, b_vals, color='#1f77b4', linewidth=1.4,
                 marker='o', markersize=3,
                 label=f'Original ({base.parsed.plan_name})')
        ax2.plot(s_years, s_vals, color='#2ca02c', linewidth=1.8,
                 marker='o', markersize=3, label='Manuellt förslag')
        ax2.axhline(0, color='#888', linewidth=0.8, linestyle='--')
        ax2.set_xlabel('År')
        ax2.set_ylabel(f'{kvar_label} (kr)')
        ax2.grid(True, axis='y', linestyle=':', alpha=0.5)
        xlim_now = getattr(self, '_manual_shared_xlim', None)
        if xlim_now:
            self._apply_manual_year_axis(ax2, xlim_now[0], xlim_now[1])
        ax2.legend(loc='best', fontsize=8)
        ax2.yaxis.set_major_formatter(FuncFormatter(lambda v, _: fmt_kr(v)))
        # Delad x-range + margin så åren alignas med Gantt/månadsinkomst
        xlim = getattr(self, '_manual_shared_xlim', None)
        if xlim:
            ax2.set_xlim(*xlim)
        self._apply_manual_fig_margins(
            self.manual_kvar_fig, top=0.95, bottom=0.17,
        )
        self.manual_kvar_canvas.draw_idle()

        # ---- Månadsinkomst-graf (netto per månad vs utgifter) ----
        ax3 = self.manual_income_ax
        ax3.clear()
        m_x = [m.year + (m.month - 1) / 12.0 for m in synth_calc.monthly]
        m_income = [m.after_tax or 0 for m in synth_calc.monthly]
        m_expense = [m.utgifter or 0 for m in synth_calc.monthly]
        if m_x:
            ax3.plot(m_x, m_income, color='#2ca02c', linewidth=1.4,
                     label='Netto-inkomst manuellt förslag')
            ax3.plot(m_x, m_expense, color='#c0392b', linewidth=1.4,
                     linestyle='--', label='Utgifter')
            # Skatte-sänkning-markeringar vid årsskiften där netto-andelen
            # ökar markant (samma logik som i månadsinkomst-fliken)
            prev_ratio = None
            for m in synth_calc.monthly:
                if not m.before_tax or m.after_tax is None or m.before_tax <= 0:
                    continue
                ratio = m.after_tax / m.before_tax
                if (prev_ratio is not None and m.month == 1
                        and ratio - prev_ratio > 0.03):
                    ax3.axvline(x=m.year, color='#5a7', linestyle=':',
                                alpha=0.6, linewidth=1.2)
                    ax3.annotate(
                        f'{m.year}: lägre skatt ({m.age} år)',
                        xy=(m.year, 0), xycoords=('data', 'axes fraction'),
                        xytext=(2, -14), textcoords='offset points',
                        fontsize=7, color='#3a7', ha='left',
                    )
                prev_ratio = ratio
        ax3.set_xlabel('År')
        ax3.set_ylabel('kr / mån')
        ax3.set_title('Månadsinkomst (efter skatt) vs utgifter')
        ax3.grid(True, axis='y', linestyle=':', alpha=0.5)
        xlim_now = getattr(self, '_manual_shared_xlim', None)
        if xlim_now:
            self._apply_manual_year_axis(ax3, xlim_now[0], xlim_now[1])
        ax3.legend(loc='best', fontsize=8)
        ax3.yaxis.set_major_formatter(FuncFormatter(lambda v, _: fmt_kr(v)))
        # Delad x-range + margin så åren alignas med Gantt/kvar
        xlim = getattr(self, '_manual_shared_xlim', None)
        if xlim:
            ax3.set_xlim(*xlim)
        self._apply_manual_fig_margins(
            self.manual_income_fig, top=0.90, bottom=0.17,
        )
        self.manual_income_canvas.draw_idle()

        # Info-rad
        base_end = b_vals[-1] if b_vals else 0
        synth_end = s_vals[-1] if s_vals else 0
        def _sum_def(c):
            return sum(-m.overskott_man for m in c.monthly
                       if m.overskott_man is not None and m.overskott_man < 0)
        base_def = _sum_def(base_calc)
        synth_def = _sum_def(synth_calc)
        self.manual_info_var.set(
            f'Manuellt förslag  ·  Slutvärde: {fmt_kr(synth_end)} kr '
            f'(orig {fmt_kr(base_end)})  ·  '
            f'Totalt underskott: {fmt_kr(synth_def)} kr '
            f'(orig {fmt_kr(base_def)})'
        )

    def _manual_copy_from_suggest(self):
        """Fyll manuellt-fliken med configs från senaste Föreslå-körningen."""
        info = getattr(self, '_suggest_last_result', None)
        if not info:
            self.manual_status.config(
                text='Kör Föreslå plan först.', foreground='#a00',
            )
            return
        # Sätt utgångsplan
        self.manual_base_var.set(info['base'])
        # Vänta lite så _on_manual_base_changed har byggt UI, sen skriv över
        def _apply():
            src_by_name = {c['name']: c for c in info['configs']}
            for mc in self._manual_configs:
                sc = src_by_name.get(mc['name'])
                if sc is None:
                    continue
                start = sc.get('start') or mc['orig_ins'].start or (2027, 1)
                dur = sc.get('dur')
                try:
                    mc['sy_var'].set(start[0])
                    mc['sm_var'].set(start[1])
                    if dur is None:
                        mc['livet_var'].set(True)
                    else:
                        mc['livet_var'].set(False)
                        mc['dy_var'].set(dur[0])
                        mc['dm_var'].set(dur[1])
                except tk.TclError:
                    pass
            self.manual_status.config(
                text='Kopierat från Föreslå.', foreground='#080',
            )
            self._schedule_manual_recalc()
        self.top.after(50, _apply)

    def _manual_create_plan_tab(self):
        """Skapa MAN_FROM_XYZ som ny plan-flik i huvudfönstret."""
        base = self._get_manual_base_tab()
        synth = self._manual_last_synth
        if base is None or synth is None:
            self.manual_status.config(
                text='Välj utgångsplan och ange configs.', foreground='#a00',
            )
            return
        new_name = f'MAN_FROM_{base.parsed.plan_name}'
        existing = {
            t.parsed.plan_name for t in self.app.tabs
            if t.parsed is not None
        }
        final_name = new_name
        n = 2
        while final_name in existing:
            final_name = f'{new_name} #{n}'
            n += 1
        import copy
        synth_copy = copy.deepcopy(synth)
        synth_copy.plan_name = final_name
        tab = self.app.add_tab(select=True)
        try:
            tab.apply_parsed(synth_copy)
        except Exception as e:
            self.manual_status.config(
                text=f'Fel: {e}', foreground='#a00',
            )
            return
        self.manual_status.config(
            text=f'Skapade fliken "{final_name}" i huvudfönstret.',
            foreground='#080',
        )
        self._refresh_manual_bases()
