"""PlanTab: en flik i huvudfönstret med en uttagsplan (tabell, grafer,
försäkringar).
"""

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.offsetbox import (
    AnnotationBbox, DrawingArea, HPacker, TextArea, VPacker,
)
from matplotlib.patches import Circle
from matplotlib.ticker import FuncFormatter, MultipleLocator

from parsing import Insurance, ParsedPlan, display_name, parse_minpension_text
from app_common import (
    INSURANCE_COLORS, KVAR_COLORS, KVAR_LABELS, PASTE_PLACEHOLDER,
)
from calc import (
    CalculatedPlan, _insurance_active_in_month, _insurance_active_in_year,
    _insurance_months_in_year, _monthly_per_insurance_amounts,
    _yearly_per_insurance_amounts, calculate_plan, fmt_kr,
    insurance_payout_totals,
)
from pdf_export import export_to_pdf
from ui_common import (
    _auto_hide_scrollbar, _make_dot_image, _make_insurance_strip_image,
    _open_with_default_app,
)


class PlanTab:
    """En plan-flik med UI och state (paste, försäkringar, tabeller, diagram, PDF)."""

    def __init__(self, app, notebook: ttk.Notebook):
        self.app = app
        self.notebook = notebook
        self.frame = ttk.Frame(notebook)
        notebook.add(self.frame, text='Ny plan')

        self.parsed: Optional[ParsedPlan] = None
        self.calc: Optional[CalculatedPlan] = None
        self.fetched_at: Optional[str] = None  # ISO datum-tid när planen hämtades via wizarden
        self._dot_images = []  # behåll referenser till PhotoImage så de inte tas bort
        self.hover_line = None  # vertikal hover-linje i diagrammet
        self.hover_text = None  # flytande tooltip
        self._parse_after_id = None  # id för debouncad on_parse
        self._chart_dirty = True   # diagrammet behöver ritas vid nästa render
        self._kvar_lines = []      # set av Line2D efter chart render
        self._placeholder_visible = False  # placeholder-text i paste-rutan
        self._table_tooltip = None       # Toplevel som visar försäkringar för hovered rad
        self._table_tooltip_row = None
        self._tooltip_dots = {}          # cache av PhotoImage per färg
        self._build_ui()
        self._show_paste_placeholder()

    def _update_tab_text(self, name: str):
        try:
            self.notebook.tab(self.frame, text=name or 'Ny plan')
        except tk.TclError:
            pass
        # Uppdatera även "Aktiv plan"-rutan om denna flik är aktiv
        self.app._update_active_plan_label()
        # Visa/dölj "ingen plan inläst"-texten i huvudfönstret
        self.app._update_no_plan_view()

    def _build_ui(self):
        # Kol 0 (vänster): försäkringslistan, fast bredd
        # Kol 1 (höger): årstabell + diagram, får all extra bredd.
        # (Månadsvis detalj ligger i ett eget fönster, se monthly_detail_window.)
        self.frame.columnconfigure(0, weight=0, minsize=380)
        self.frame.columnconfigure(1, weight=1, minsize=500)
        self.frame.rowconfigure(0, weight=1)

        # ---- Vänster panel: paste + försäkringar ----
        left = ttk.Frame(self.frame, padding=8)
        left.grid(row=0, column=0, sticky='nsew')
        left.columnconfigure(0, weight=1)

        # paste_text-widgeten behålls (används av bef. kod via self.paste_text)
        # men grid:as INTE i huvudfönstret. Visas i popup-dialog via
        # _open_paste_dialog som når via Verktyg → "Klistra in kopierad
        # text från minpension.se...". width=20 behålls för kompatibilitet.
        self.paste_text = tk.Text(left, height=8, width=20, wrap='word')
        # <<Modified>> fyrar efter alla ändringar (paste, typning, programmatisk insert).
        # Vi debouncar on_parse 150 ms efter senaste ändring.
        self.paste_text.bind('<<Modified>>', self._on_text_modified)
        # Rensa text-arean innan ny paste så ny inklistring inte adderas till gammal
        self.paste_text.bind('<<Paste>>', self._on_text_paste, add='+')
        # Ctrl+A markerar all text (Tk Text defaultar inte till select-all)
        self.paste_text.bind('<Control-a>', self._select_all_text)
        self.paste_text.bind('<Control-A>', self._select_all_text)
        # Placeholder-text när rutan är tom
        self.paste_text.tag_configure('placeholder', foreground='#888')
        self.paste_text.bind('<FocusIn>', self._on_paste_focus_in, add='+')
        self.paste_text.bind('<FocusOut>', self._on_paste_focus_out, add='+')
        self.paste_menu = tk.Menu(self.frame, tearoff=False)
        self.paste_menu.add_command(
            label="Klistra in",
            command=lambda: self.paste_text.event_generate('<<Paste>>'),
        )
        self.paste_text.bind('<Button-3>', self._show_paste_menu)

        ins_frame = ttk.LabelFrame(left, text="Försäkringar (auto-fylld)", padding=6)
        ins_frame.grid(row=0, column=0, sticky='nsew', pady=(0, 4))
        ins_frame.columnconfigure(0, weight=1)
        ins_frame.rowconfigure(1, weight=1)
        # Förklaring till totalraderna — visas bara när planen har sådana
        self.ins_totals_label = ttk.Label(
            ins_frame, text='', foreground='#666666',
            font=('TkDefaultFont', 9), wraplength=320, justify='left',
        )
        self.ins_totals_label.grid(
            row=0, column=0, columnspan=2, sticky='w', pady=(0, 4),
        )
        self.ins_totals_label.grid_remove()
        self.ins_tree = ttk.Treeview(ins_frame, show='tree', height=20)
        self.ins_tree.column('#0', width=320, stretch=True)
        self.ins_tree.tag_configure(
            'details', foreground='#666666',
            font=('TkDefaultFont', 9),
        )
        # Varannan försäkring får ljusgrå bakgrund för visuell separation
        self.ins_tree.tag_configure('pair_a', background='#ffffff')
        self.ins_tree.tag_configure('pair_b', background='#f0f0f0')
        ins_ysb = ttk.Scrollbar(ins_frame, orient='vertical', command=self.ins_tree.yview)
        self.ins_tree.configure(yscrollcommand=ins_ysb.set)
        self.ins_tree.grid(row=1, column=0, sticky='nsew')
        ins_ysb.grid(row=1, column=1, sticky='ns')
        left.rowconfigure(0, weight=1)

        # ---- Höger panel: resultat + diagram + export ----
        right = ttk.Frame(self.frame, padding=8)
        right.grid(row=0, column=1, sticky='nsew')
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=2)
        right.rowconfigure(1, weight=3)

        result_frame = ttk.LabelFrame(right, text="Årlig sammanfattning", padding=6)
        result_frame.grid(row=0, column=0, sticky='nsew')
        result_frame.columnconfigure(0, weight=1)
        result_frame.rowconfigure(0, weight=1)
        cols = ('year', 'age', 'osk',
                'acc1', 'kvar1', 'acc2', 'kvar2', 'acc3', 'kvar3')
        # Korta envradiga rubriker för kvar-kolumnerna; fulla namnen används
        # i diagrammets legend, tooltipen och checkboxarna under "Visa i diagram".
        labels = ('År', 'Ålder', 'Diff/år',
                  'Ack diff #1', 'Spara allt',
                  'Ack diff #2', 'Spara inget',
                  'Ack diff #3', 'Spara hälften')
        # Egen Treeview-stil utan disclosure-triangel-utrymme i tree-kolumnen
        # (vi har inga child-rader → den reserverade indikator-platsen blev
        # bara "luft" på vänstra sidan av Försäkr.-kolumnen)
        _compact_style = ttk.Style()
        if _compact_style.layout('Compact.Treeview.Item'):
            pass  # redan registrerad
        try:
            _compact_style.layout('Compact.Treeview.Item', [
                ('Treeitem.padding', {'sticky': 'nswe', 'children': [
                    ('Treeitem.image', {'side': 'left', 'sticky': ''}),
                    ('Treeitem.text', {'sticky': 'nswe'}),
                ]}),
            ])
        except tk.TclError:
            pass
        self.result_tree = ttk.Treeview(
            result_frame, columns=cols, show='tree headings', height=12,
            style='Compact.Treeview',
        )
        # Tree-kolumnen (#0) bär en horisontell strip av försäkrings-cirklar.
        # Bredden anpassas dynamiskt i recalculate baserat på antal försäkringar.
        self.result_tree.heading('#0', text='Försäkr.')
        self.result_tree.column('#0', width=60, minwidth=30, anchor='w', stretch=False)
        yearly_widths = {
            'year': 55, 'age': 45, 'osk': 75,
            'acc1': 90, 'kvar1': 75,
            'acc2': 90, 'kvar2': 75,
            'acc3': 90, 'kvar3': 90,
        }
        for c, label in zip(cols, labels):
            self.result_tree.heading(c, text=label)
            anchor = 'center' if c in ('year', 'age') else 'e'
            w = yearly_widths.get(c, 75)
            self.result_tree.column(c, width=w, minwidth=w, anchor=anchor, stretch=False)
        ysb = ttk.Scrollbar(result_frame, orient='vertical', command=self.result_tree.yview)
        xsb = ttk.Scrollbar(result_frame, orient='horizontal', command=self.result_tree.xview)
        self.result_tree.configure(
            yscrollcommand=ysb.set,
            xscrollcommand=_auto_hide_scrollbar(xsb),
        )
        # Zebra-rand per rad (varje år)
        self.result_tree.tag_configure('row_a', background='#ffffff')
        self.result_tree.tag_configure('row_b', background='#f0f0f0')
        self.result_tree.grid(row=0, column=0, sticky='nsew')
        # Tooltip som visar aktiva försäkringar för hovered rad
        self.result_tree.bind('<Motion>', self._on_result_row_motion)
        self.result_tree.bind('<Leave>', self._hide_table_tooltip)
        ysb.grid(row=0, column=1, sticky='ns')
        xsb.grid(row=1, column=0, sticky='ew')

        chart_frame = ttk.LabelFrame(right, text="Kvar över tid", padding=6)
        chart_frame.grid(row=1, column=0, sticky='nsew', pady=(6, 0))
        chart_frame.columnconfigure(0, weight=1)
        chart_frame.rowconfigure(0, weight=1)
        self.fig = Figure(figsize=(8, 4), dpi=80)
        self.ax = self.fig.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.fig, master=chart_frame)
        self.canvas.get_tk_widget().grid(row=0, column=0, sticky='nsew')
        self.canvas.mpl_connect('motion_notify_event', self._on_chart_hover)
        self.canvas.mpl_connect('axes_leave_event', self._on_chart_leave)
        self.canvas.mpl_connect('figure_leave_event', self._on_chart_leave)
        # Position-läsare nere till vänster (uppdateras varje muspekarrörelse,
        # till skillnad från popup som hoppar mellan hela år)
        self.chart_pos_label = ttk.Label(
            chart_frame, text='', anchor='w',
            font=('TkDefaultFont', 9), foreground='#555',
        )
        self.chart_pos_label.grid(row=1, column=0, sticky='ew', pady=(2, 0))
        # Lägsta-värde per synlig Kvar-kurva — fast text, uppdateras bara
        # vid chart-rendering / visibility-change
        self.chart_min_frame = ttk.Frame(chart_frame)
        self.chart_min_frame.grid(row=2, column=0, sticky='ew')

        bottom = ttk.Frame(right)
        bottom.grid(row=2, column=0, sticky='ew', pady=(6, 0))
        ttk.Button(bottom, text="Exportera PDF", command=self.on_export_pdf).pack(side='right')

    # ---- Callbacks ----

    def _on_text_paste(self, event):
        """Rensa text-arean innan default-paste så ny text ersätter den gamla."""
        # Om placeholder är synlig — ta bort den först (annars tas tagg och text bort tillsammans)
        self._clear_paste_placeholder()
        self.paste_text.delete('1.0', 'end')

    def _select_all_text(self, event):
        self.paste_text.tag_add('sel', '1.0', 'end-1c')
        self.paste_text.mark_set('insert', '1.0')
        return 'break'

    # ---- Placeholder ----

    def _show_paste_placeholder(self):
        """Visa hjälp-texten om rutan är tom och inte fokuserad."""
        if self._placeholder_visible:
            return
        if self.paste_text.get('1.0', 'end-1c').strip():
            return
        self.paste_text.insert('1.0', PASTE_PLACEHOLDER, ('placeholder',))
        self._placeholder_visible = True
        self.paste_text.edit_modified(False)

    def _clear_paste_placeholder(self):
        """Ta bort placeholder-texten (kallas vid focus eller paste)."""
        if not self._placeholder_visible:
            return
        self.paste_text.delete('1.0', 'end')
        self._placeholder_visible = False
        self.paste_text.edit_modified(False)

    def _on_paste_focus_in(self, event):
        self._clear_paste_placeholder()

    def _on_paste_focus_out(self, event):
        self._show_paste_placeholder()

    def _on_text_modified(self, event):
        # <<Modified>> behöver återställas för att fyra igen vid nästa ändring
        if not self.paste_text.edit_modified():
            return
        self.paste_text.edit_modified(False)
        # Hoppa över parse om bara placeholder syns
        if self._placeholder_visible:
            return
        # Vid programmatisk inläsning av planer undertrycks både dirty och parse
        if self.app._suppress_dirty:
            return
        self.app._mark_plans_dirty()
        # Debouncad parse — schemalägg, avbryt eventuell tidigare schemaläggning
        if self._parse_after_id is not None:
            try:
                self.frame.after_cancel(self._parse_after_id)
            except tk.TclError:
                pass
        self._parse_after_id = self.frame.after(150, self._do_parse)

    def _do_parse(self):
        self._parse_after_id = None
        self.on_parse()

    def _on_chart_hover(self, event):
        if not self.calc or not self.calc.yearly or event.inaxes != self.ax:
            return
        if event.xdata is None:
            return

        # Position-läsaren under grafen: visar exakt y-värde vid muspekaren,
        # avrundat till närmaste 10 000 kr. Uppdateras pixel-för-pixel (i
        # motsats till popup som hoppar mellan hela år). Format: YYYY.M där
        # M är månadsnumret 1-12 (Jan-Dec) härlett från fraktionen av året.
        if event.ydata is not None:
            year_int = int(event.xdata)
            frac = event.xdata - year_int
            month = min(12, max(1, int(frac * 12) + 1))
            y_rounded = round(event.ydata / 10_000) * 10_000
            self.chart_pos_label.config(
                text=f'År {year_int}.{month}:  {fmt_kr(y_rounded)} kr',
            )

        years = [y.year for y in self.calc.yearly]
        pre_year = years[0] - 1 if years else None
        candidates = ([pre_year] if pre_year is not None else []) + years
        c_idx = min(range(len(candidates)), key=lambda i: abs(candidates[i] - event.xdata))
        year = candidates[c_idx]
        is_start = pre_year is not None and year == pre_year

        if self.hover_line is None:
            self.hover_line = self.ax.axvline(
                x=year, color='#888888', linestyle='--', alpha=0.6, linewidth=1,
            )
        else:
            self.hover_line.set_xdata([year, year])
            self.hover_line.set_visible(True)

        # Specialfall: startpunkten före planen — visa ursprungssparandet
        if is_start:
            sparande = self.app.get_sparande() or 0.0
            children = [
                TextArea(f"År {year} (start)", textprops=dict(fontsize=9, weight='bold')),
                TextArea(f"Ursprungssparande: {fmt_kr(sparande)}",
                         textprops=dict(fontsize=9)),
            ]
            content = VPacker(children=children, align='left', pad=2, sep=3)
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

        y = self.calc.yearly[c_idx - (1 if pre_year is not None else 0)]

        # Bygg tooltip-innehåll
        children = [
            TextArea(f"År {year}, {y.age} år", textprops=dict(fontsize=9)),
            TextArea(f"Utgifter: {fmt_kr(y.utgifter_man)}/mån", textprops=dict(fontsize=9)),
        ]

        # Kvar #1/#2/#3 med färgade streck framför (hoppa över dolda)
        kvar_values = (y.kvar_1, y.kvar_2, y.kvar_3)
        states = [v.get() for v in self.app.show_kvar_vars]
        for k_idx, kvar in enumerate(kvar_values):
            if not states[k_idx]:
                continue
            da = DrawingArea(20, 6, 0, 0)
            da.add_artist(Line2D(
                [0, 20], [3, 3], color=KVAR_COLORS[k_idx], linewidth=2,
            ))
            row = HPacker(
                children=[da, TextArea(f"{KVAR_LABELS[k_idx]}: {fmt_kr(kvar)}",
                                       textprops=dict(fontsize=9))],
                align='center', pad=0, sep=4,
            )
            children.append(row)

        # Aktiva försäkringar med färgade cirklar
        active = []
        if self.parsed and self.parsed.insurances:
            for i, ins in enumerate(self.parsed.insurances):
                if _insurance_active_in_year(ins, year):
                    color = INSURANCE_COLORS[i % len(INSURANCE_COLORS)]
                    active.append((color, ins.name))

        if active:
            children.append(TextArea(
                "Aktiva försäkringar:",
                textprops=dict(fontsize=8, weight='bold'),
            ))
            for color, name in active:
                da = DrawingArea(10, 10, 0, 0)
                da.add_artist(Circle((5, 5), 4, color=color))
                ta = TextArea(name, textprops=dict(fontsize=8))
                row = HPacker(children=[da, ta], align='center', pad=0, sep=4)
                children.append(row)

        content = VPacker(children=children, align='left', pad=2, sep=3)

        # Position: x följer året (nära linjen), y fast högt upp i grafen
        # oberoende av muspekarens y-position. Växla sida så den inte går utanför.
        xmin, xmax = self.ax.get_xlim()
        if year < (xmin + xmax) / 2:
            xybox = (10, -10)
            box_alignment = (0, 1)  # top-left vid xy + offset
        else:
            xybox = (-10, -10)
            box_alignment = (1, 1)  # top-right vid xy + offset

        # AnnotationBbox stödjer inte enkel uppdatering — ta bort och skapa nytt
        if self.hover_text is not None:
            try:
                self.hover_text.remove()
            except Exception:
                pass
        self.hover_text = AnnotationBbox(
            content, xy=(year, 0.98),
            xycoords=('data', 'axes fraction'),  # x i data, y i axel-fraktion
            xybox=xybox, boxcoords='offset points',
            box_alignment=box_alignment,
            bboxprops=dict(boxstyle='round,pad=0.4', fc='#ffffe0', ec='#888888', alpha=0.95),
            zorder=10,
        )
        self.ax.add_artist(self.hover_text)

        self.canvas.draw_idle()

    # ---- Tooltip för Årlig sammanfattning ----

    def _on_result_row_motion(self, event):
        """Visa tooltip med aktiva försäkringar för raden under muspekaren."""
        if not self.parsed or not self.parsed.insurances:
            self._hide_table_tooltip()
            return
        # Hoppa över heading/separator-områden — identify_row ger annars
        # närmaste rad istället för '' när cursorn är ovanför första raden
        region = self.result_tree.identify_region(event.x, event.y)
        if region not in ('cell', 'tree'):
            self._hide_table_tooltip()
            return
        row_id = self.result_tree.identify_row(event.y)
        if not row_id:
            self._hide_table_tooltip()
            return
        if row_id == self._table_tooltip_row:
            return  # samma rad → behåll tooltipen
        values = self.result_tree.item(row_id, 'values')
        if not values:
            return
        try:
            year = int(values[0])
        except (ValueError, TypeError):
            return
        self._show_table_tooltip(year, event, row_id=row_id, tree=self.result_tree)
        self._table_tooltip_row = row_id

    def _on_monthly_row_motion(self, event, tree):
        """Tooltip för Månadsvis detalj-tabellen — visar år+månad. `tree` är
        tabellen i Månadsvis detalj-fönstret (den ligger inte i fliken)."""
        if not self.parsed or not self.parsed.insurances:
            self._hide_table_tooltip()
            return
        region = tree.identify_region(event.x, event.y)
        if region not in ('cell', 'tree'):
            self._hide_table_tooltip()
            return
        row_id = tree.identify_row(event.y)
        if not row_id:
            self._hide_table_tooltip()
            return
        if row_id == self._table_tooltip_row:
            return
        values = tree.item(row_id, 'values')
        if not values or len(values) < 2:
            return
        try:
            year = int(values[0])
            month = int(values[1])
        except (ValueError, TypeError):
            return
        self._show_table_tooltip(
            year, event, row_id=row_id, tree=tree, month=month,
        )
        self._table_tooltip_row = row_id

    def _show_table_tooltip(self, year, event, row_id=None, tree=None, month=None):
        self._destroy_table_tooltip()
        if tree is None:
            tree = self.result_tree
        items = []
        if month is not None:
            for i, ins in enumerate(self.parsed.insurances):
                if _insurance_active_in_month(ins, year, month):
                    color = INSURANCE_COLORS[i % len(INSURANCE_COLORS)]
                    items.append((i, color, ins.name, 1))
        else:
            for i, ins in enumerate(self.parsed.insurances):
                months = _insurance_months_in_year(ins, year)
                if months > 0:
                    color = INSURANCE_COLORS[i % len(INSURANCE_COLORS)]
                    items.append((i, color, ins.name, months))
        if not items:
            return
        # Per-försäkring månadsbelopp (om data finns)
        amounts_by_idx = {}
        if month is not None:
            data = _monthly_per_insurance_amounts(self.parsed, year, month)
            title = f'Aktiva försäkringar år {year} månad {month:02d}:'
        else:
            data = _yearly_per_insurance_amounts(self.parsed, year)
            title = f'Aktiva försäkringar år {year}:'
        for entry in data:
            amounts_by_idx[entry['idx']] = entry
        has_amounts = bool(amounts_by_idx)

        BG = '#ffffe0'
        tw = tk.Toplevel(self.frame)
        tw.wm_overrideredirect(True)
        tw.withdraw()  # placera först, visa sen
        tw.configure(bg=BG, highlightbackground='#888', highlightthickness=1)
        tk.Label(
            tw, text=title,
            font=('TkDefaultFont', 9, 'bold'),
            bg=BG, padx=6, pady=2, anchor='w',
        ).pack(anchor='w', fill='x', pady=(2, 0))

        if has_amounts:
            # Tre-kolumns grid: [dot+namn] [före skatt kr/mån] [efter skatt kr/mån]
            grid = tk.Frame(tw, bg=BG)
            grid.pack(anchor='w', fill='x', padx=6, pady=(0, 2))
            tk.Label(
                grid, text='', bg=BG, font=('TkDefaultFont', 9, 'bold'),
            ).grid(row=0, column=0, sticky='w')
            tk.Label(
                grid, text='Före skatt', bg=BG,
                font=('TkDefaultFont', 9, 'bold'),
            ).grid(row=0, column=1, sticky='e', padx=(12, 0))
            tk.Label(
                grid, text='Efter skatt', bg=BG,
                font=('TkDefaultFont', 9, 'bold'),
            ).grid(row=0, column=2, sticky='e', padx=(12, 0))

            def _fmt_range(lo, hi):
                if lo == hi:
                    return f'{fmt_kr(lo)} kr/mån'
                return f'{fmt_kr(lo)}–{fmt_kr(hi)} kr/mån'

            sum_b_mo = 0  # summa av månadsbelopp (varje försäkrings min-belopp)
            sum_a_mo = 0
            for r, (i, color, name, months) in enumerate(items, start=1):
                if color not in self._tooltip_dots:
                    self._tooltip_dots[color] = _make_dot_image(color, size=12)
                name_frame = tk.Frame(grid, bg=BG)
                name_frame.grid(row=r, column=0, sticky='w')
                tk.Label(
                    name_frame, image=self._tooltip_dots[color], bg=BG,
                ).pack(side='left')
                # Månads-suffix gäller bara årsvyn — i månadsvyn är 'months'
                # alltid 1 och meningslöst att visa
                if month is None and months < 12:
                    suffix = f' ({months} mån)'
                else:
                    suffix = ''
                tk.Label(
                    name_frame, text=name + suffix, bg=BG,
                    font=('TkDefaultFont', 9), padx=4, anchor='w',
                ).pack(side='left', anchor='nw')
                entry = amounts_by_idx.get(i)
                if entry:
                    before_s = _fmt_range(entry['before_mo'], entry['before_mo_max'])
                    after_s = _fmt_range(entry['after_mo'], entry['after_mo_max'])
                    sum_b_mo += entry['before_mo']
                    sum_a_mo += entry['after_mo']
                else:
                    before_s = '—'
                    after_s = '—'
                tk.Label(
                    grid, text=before_s, bg=BG,
                    font=('TkDefaultFont', 9), anchor='e',
                ).grid(row=r, column=1, sticky='e', padx=(12, 0))
                tk.Label(
                    grid, text=after_s, bg=BG,
                    font=('TkDefaultFont', 9), anchor='e',
                ).grid(row=r, column=2, sticky='e', padx=(12, 0))
            # Total-rad — summan av kr/mån när alla räknade försäkringar är aktiva
            sep = tk.Frame(grid, bg='#888', height=1)
            sep.grid(row=len(items) + 1, column=0, columnspan=3, sticky='ew', pady=(2, 2))
            tk.Label(
                grid, text='Summa per månad', bg=BG,
                font=('TkDefaultFont', 9, 'bold'),
            ).grid(row=len(items) + 2, column=0, sticky='w')
            tk.Label(
                grid, text=f'{fmt_kr(sum_b_mo)} kr/mån', bg=BG,
                font=('TkDefaultFont', 9, 'bold'), anchor='e',
            ).grid(row=len(items) + 2, column=1, sticky='e', padx=(12, 0))
            tk.Label(
                grid, text=f'{fmt_kr(sum_a_mo)} kr/mån', bg=BG,
                font=('TkDefaultFont', 9, 'bold'), anchor='e',
            ).grid(row=len(items) + 2, column=2, sticky='e', padx=(12, 0))
        else:
            # Manuell paste utan per-försäkring-belopp — visa bara aktiva
            # försäkringar (inga belopp). I månadsvyn är varje rad per def
            # aktiv hela månaden, så inget månads-suffix.
            for i, color, name, months in items:
                row = tk.Frame(tw, bg=BG)
                row.pack(anchor='w', fill='x', padx=4)
                if color not in self._tooltip_dots:
                    self._tooltip_dots[color] = _make_dot_image(color, size=12)
                tk.Label(row, image=self._tooltip_dots[color], bg=BG).pack(side='left')
                if month is not None:
                    suffix = ''
                elif months >= 12:
                    suffix = ' (hela året)'
                else:
                    suffix = f' ({months} mån)'
                tk.Label(
                    row, text=name + suffix, bg=BG,
                    font=('TkDefaultFont', 9), padx=4,
                    wraplength=280, justify='left',
                ).pack(side='left', anchor='nw')
        tk.Frame(tw, bg=BG, height=4).pack()

        # Beräkna position så tooltipen INTE överlappar raden under muspekaren.
        # Default: under raden. Om det inte får plats nedåt: ovanför raden.
        tw.update_idletasks()
        h = tw.winfo_reqheight()
        x = event.x_root + 8
        bbox = tree.bbox(row_id) if row_id else None
        if bbox:
            rx, ry, rw, rh = bbox
            tree_y = tree.winfo_rooty()
            row_top = tree_y + ry
            row_bottom = tree_y + ry + rh
            screen_h = self.frame.winfo_screenheight()
            y_below = row_bottom + 4
            if y_below + h <= screen_h:
                y = y_below
            else:
                y = max(0, row_top - h - 4)
        else:
            y = event.y_root + 20  # fallback
        tw.wm_geometry(f'+{x}+{y}')
        tw.deiconify()
        self._table_tooltip = tw

    def _hide_table_tooltip(self, event=None):
        self._destroy_table_tooltip()
        self._table_tooltip_row = None

    def _destroy_table_tooltip(self):
        if self._table_tooltip is not None:
            try:
                self._table_tooltip.destroy()
            except tk.TclError:
                pass
            self._table_tooltip = None

    def _on_chart_leave(self, event):
        if self.hover_line is not None:
            self.hover_line.set_visible(False)
        if self.hover_text is not None:
            self.hover_text.set_visible(False)
        self.chart_pos_label.config(text='')
        self.canvas.draw_idle()

    def _show_paste_menu(self, event):
        self.paste_text.focus_set()
        try:
            self.paste_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.paste_menu.grab_release()

    def _clear_outputs(self):
        """Återställ alla resultat-vyer i denna plan till tomt läge."""
        self.parsed = None
        self.calc = None
        self.ins_tree.delete(*self.ins_tree.get_children())
        self.ins_totals_label.grid_remove()
        self.result_tree.delete(*self.result_tree.get_children())
        self.app._refresh_monthly_window(self)
        self.ax.clear()
        self.canvas.draw()
        self._update_chart_min_label()
        self._update_tab_text('Ny plan')

    def _fill_insurance_tree(self):
        """Fyll försäkringslistan: namnrad, detaljrad med start och längd
        samt — när planen har belopp per försäkring — en rad med totalt
        beräknad utbetalning fram till planens slut."""
        self.ins_tree.delete(*self.ins_tree.get_children())
        self._dot_images = []
        insurances = self.parsed.insurances if self.parsed else []
        end_age = self.app.get_end_age()
        self._ins_tree_end_age = end_age
        totals = (
            insurance_payout_totals(self.parsed, end_age) if self.parsed else []
        )
        if any(t is not None for t in totals):
            if self.parsed.birth_year:
                end_year = self.parsed.birth_year + end_age
            else:
                end_year = self.parsed.breakpoints[-1].date[0] + 30
            self.ins_totals_label.config(text=(
                f'Totalt = beräknad sammanlagd utbetalning till planens '
                f'slut, år {end_year}.'
            ))
            self.ins_totals_label.grid()
        else:
            self.ins_totals_label.grid_remove()
        for i, ins in enumerate(insurances):
            bg_tag = 'pair_a' if i % 2 == 0 else 'pair_b'
            color = INSURANCE_COLORS[i % len(INSURANCE_COLORS)]
            dot = _make_dot_image(color)
            self._dot_images.append(dot)
            start = f"{ins.start[0]}-{ins.start[1]:02d}" if ins.start else '?'
            dur = (
                f"{ins.duration[0]} år, {ins.duration[1]} mån"
                if ins.duration else 'Livsvarigt'
            )
            self.ins_tree.insert(
                '', 'end', text=' ' + display_name(ins), image=dot,
                tags=(bg_tag,),
            )
            self.ins_tree.insert(
                '', 'end', text=f'        {start}, {dur}',
                tags=(bg_tag, 'details'),
            )
            if totals[i] is not None:
                before, after = totals[i]
                text = f'        Totalt {fmt_kr(before)} kr före skatt'
                if after is not None:
                    text += f', {fmt_kr(after)} kr efter'
                self.ins_tree.insert(
                    '', 'end', text=text, tags=(bg_tag, 'details'),
                )

    def on_parse(self):
        text = self.paste_text.get('1.0', 'end')
        try:
            parsed = parse_minpension_text(text)
        except Exception:
            self._clear_outputs()
            return

        if not parsed.insurances and not parsed.breakpoints:
            self._clear_outputs()
            return

        self.parsed = parsed

        # Lägg till allmän pension (inkomst- och premiepension) om de inte redan finns
        first_after_date = next(
            (bp.date for bp in self.parsed.breakpoints if bp.after_tax is not None),
            None,
        )
        default_start = first_after_date or self.parsed.earliest_start or (2027, 1)
        existing = {ins.name.lower() for ins in self.parsed.insurances}
        for name in ('Inkomstpension', 'Premiepension'):
            if name.lower() not in existing:
                self.parsed.insurances.append(Insurance(
                    name=name, start=default_start, duration=None,
                ))

        self._update_tab_text(self.parsed.plan_name)

        self._fill_insurance_tree()

        self.recalculate()

        # Uppdatera Inkomst per försäkring-vyn om den visar denna flik
        if (self.app._insurance_income_window is not None
                and self.app._insurance_income_window.tab is self):
            try:
                self.app._insurance_income_window.refresh_for_tab(self)
            except tk.TclError:
                self.app._insurance_income_window = None
        # Uppdatera Jämför planer-fönstret om det är öppet (graf + matris)
        self.app._refresh_compare_window()

    def apply_parsed(self, parsed):
        """Sätt en färdig ParsedPlan direkt (t.ex. från greedy-optimering) utan
        att gå via paste-text-flödet. Uppdaterar UI och räknar om."""
        self.parsed = parsed
        # Ersätt paste_text med en beskrivande stub så placeholder inte visas
        prev = self.app._suppress_dirty
        self.app._suppress_dirty = True
        try:
            self._placeholder_visible = False
            self.paste_text.delete('1.0', 'end')
            self.paste_text.insert(
                '1.0',
                f'# {parsed.plan_name}\n'
                f'# Simulerad plan (greedy-optimering) — approximerade månadsbelopp.\n'
                f'# Ändra inte i denna ruta; den är inte parse:bar.\n',
            )
            self.paste_text.edit_modified(False)
        finally:
            self.app._suppress_dirty = prev

        self._update_tab_text(parsed.plan_name)
        self._fill_insurance_tree()
        self.recalculate()
        if (self.app._insurance_income_window is not None
                and self.app._insurance_income_window.tab is self):
            try:
                self.app._insurance_income_window.refresh_for_tab(self)
            except tk.TclError:
                self.app._insurance_income_window = None
        self.app._refresh_compare_window()

    def _best_legend_loc(self):
        """Välj det hörn (övre/nedre × vänster/höger) som har mest luft mellan
        synliga Kvar-linjer och kanten — så legenden inte täcker grafen."""
        if not self.calc or not self.calc.yearly:
            return 'upper right'
        states = [v.get() for v in self.app.show_kvar_vars]
        attrs = [a for s, a in zip(states, ('kvar_1', 'kvar_2', 'kvar_3')) if s]
        if not attrs:
            return 'upper right'
        yearly = self.calc.yearly
        n_sample = max(1, len(yearly) // 5)  # första/sista 20%

        left_vals = [getattr(y, a) for y in yearly[:n_sample] for a in attrs]
        right_vals = [getattr(y, a) for y in yearly[-n_sample:] for a in attrs]
        all_vals = [getattr(y, a) for y in yearly for a in attrs]
        g_min, g_max = min(all_vals), max(all_vals)

        # Hur mycket luft (i kr) finns mellan linjer och varje hörn?
        spaces = {
            'upper left':  g_max - max(left_vals),
            'upper right': g_max - max(right_vals),
            'lower left':  min(left_vals) - g_min,
            'lower right': min(right_vals) - g_min,
        }
        return max(spaces, key=spaces.get)

    def recalculate(self):
        if not self.parsed:
            return
        sparande = self.app.get_sparande()
        brackets = self.app.get_brackets()
        if sparande is None or not brackets:
            return

        self.calc = calculate_plan(
            self.parsed, sparande, brackets,
            growth_pct=self.app.get_growth_pct(),
            growth_mode=self.app.get_growth_mode(),
        )

        # Totalbeloppen i försäkringslistan beror på "Räkna till ålder"
        if getattr(self, '_ins_tree_end_age', None) != self.app.get_end_age():
            self._fill_insurance_tree()

        # Uppdatera årlig tabell — färg baseras på årtal (samma år = samma färg över flikar)
        self.result_tree.delete(*self.result_tree.get_children())
        # Bygg försäkrings-indikator: en cirkel per aktiv försäkring (hel = aktiv
        # hela året, halv = del av året). Cachar PhotoImage per unik kombination.
        insurances = self.parsed.insurances if self.parsed else []
        self._year_strip_images = {}  # cache: tuple-key → PhotoImage
        # Bredda #0-kolumnen så strip:en får plats (10 px/cirkel + 2 px gap + 10 padding)
        n_ins = len(insurances)
        # 8 px padding (2 vänster, 6 höger) — indikator-utrymmet borttaget
        # via Compact.Treeview-stilen så cirklarna kan börja nära kolumnkanten
        ins_col_width = max(40, n_ins * 10 + max(0, n_ins - 1) * 2 + 8)
        self.result_tree.column('#0', width=ins_col_width)
        for y in self.calc.yearly:
            tag = 'row_a' if y.year % 2 == 0 else 'row_b'
            states = []
            for i, ins in enumerate(insurances):
                months = _insurance_months_in_year(ins, y.year)
                if months == 0:
                    continue
                color = INSURANCE_COLORS[i % len(INSURANCE_COLORS)]
                states.append((color, months >= 12))
            key = tuple(states)
            img = self._year_strip_images.get(key)
            if img is None and states:
                img = _make_insurance_strip_image(list(states))
                self._year_strip_images[key] = img
            kwargs = {'values': (
                y.year,
                y.age,
                fmt_kr(y.overskott_ar),
                fmt_kr(y.acc_1), fmt_kr(y.kvar_1),
                fmt_kr(y.acc_2), fmt_kr(y.kvar_2),
                fmt_kr(y.acc_3), fmt_kr(y.kvar_3),
            ), 'tags': (tag,)}
            if img is not None:
                kwargs['image'] = img
            self.result_tree.insert('', 'end', **kwargs)

        # Månadsvis detalj-fönstret (om öppet och denna flik är aktiv)
        self.app._refresh_monthly_window(self)

        # Lazy chart-rendering: rita bara om denna flik är synlig just nu.
        # Annars markeras diagrammet som "dirty" och ritas vid första flikbyte hit.
        self._chart_dirty = True
        if self._is_active_tab():
            self._render_chart()

    def _is_active_tab(self) -> bool:
        # Under file-load skjuts ALL chart-rendering upp till slutet
        if getattr(self.app, '_initial_load_in_progress', False):
            return False
        try:
            return str(self.frame) == self.notebook.select()
        except (tk.TclError, AttributeError):
            return False

    def ensure_chart_rendered(self):
        """Rendera diagrammet om det är 'dirty' (kallas vid flikbyte)."""
        if self._chart_dirty and self.calc is not None:
            self._render_chart()

    def _render_chart(self):
        """Rita Kvar-diagrammet utifrån self.calc. Tung matplotlib-operation —
        anropas bara när fliken är synlig."""
        if self.calc is None:
            return
        sparande = self.app.get_sparande() or 0.0
        self.ax.clear()
        # Hover-artefakter förstördes av clear() — återställ refs så de lazy-skapas igen
        self.hover_line = None
        self.hover_text = None
        years = [y.year for y in self.calc.yearly]
        kvar_attrs = ('kvar_1', 'kvar_2', 'kvar_3')
        states = [v.get() for v in self.app.show_kvar_vars]
        self._kvar_lines = []
        # Startpunkt: året innan första plan-året, värde = ursprungssparandet.
        # Gör att grafen alltid visar utgångsnivån och att planer med olika
        # startår är visuellt jämförbara.
        pre_year = years[0] - 1 if years else None
        for k_idx, attr in enumerate(kvar_attrs):
            y_vals = [getattr(y, attr) for y in self.calc.yearly]
            if pre_year is not None:
                x_plot = [pre_year] + years
                y_plot = [sparande] + y_vals
            else:
                x_plot = years
                y_plot = y_vals
            line, = self.ax.plot(
                x_plot, y_plot,
                label=KVAR_LABELS[k_idx],
                color=KVAR_COLORS[k_idx], linewidth=2,
            )
            line.set_visible(states[k_idx])
            self._kvar_lines.append(line)

        growth_pct = self.app.get_growth_pct()
        title = f'Kvar över tid med {fmt_kr(sparande)} kr ursprungligt sparande'
        if growth_pct > 0:
            title += f' och {growth_pct:g}%'.replace('.', ',') + ' tillväxt'
        self.ax.set_title(title)
        self.ax.set_xlabel('År')
        self.ax.set_ylabel('Kvar av sparande (kr)')
        # Legenden visar bara synliga linjer i bästa övre hörnet
        visible = [ln for ln in self._kvar_lines if ln.get_visible()]
        if visible:
            self.ax.legend(
                visible, [ln.get_label() for ln in visible],
                loc=self._best_legend_loc(),
            )
        # Y-axel: tusenavskiljare (mellanslag, svensk stil) på tick-etiketter
        self.ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: fmt_kr(v)))

        self.ax.xaxis.set_major_locator(MultipleLocator(5))
        self.ax.xaxis.set_minor_locator(MultipleLocator(1))

        # Y minor: 50 000 kr default (extra synlig referensnivå);
        # höj steget om data-range är extremt så vi inte får 1000+ ticks
        ymin, ymax = self.ax.get_ylim()
        range_y = max(1.0, ymax - ymin)
        y_step = 10_000_000
        for candidate in (50_000, 100_000, 250_000, 500_000,
                          1_000_000, 2_000_000, 5_000_000):
            if range_y / candidate <= 80:
                y_step = candidate
                break
        self.ax.yaxis.set_minor_locator(MultipleLocator(y_step))

        # Lite längre + tjockare streck på y-axelns 50 000-nivå
        self.ax.tick_params(axis='y', which='major', length=8, width=1.2)
        self.ax.tick_params(axis='y', which='minor', length=5, width=0.8)

        # Grid: separata stilar per axel + nivå så y-minor (50 000) syns tydligt
        self.ax.grid(which='major', axis='x', alpha=0.4, linewidth=0.8)
        self.ax.grid(which='minor', axis='x', alpha=0.15, linewidth=0.5)
        self.ax.grid(which='major', axis='y', alpha=0.45, linewidth=1.2)
        self.ax.grid(which='minor', axis='y', alpha=0.30, linewidth=0.8)

        self.fig.tight_layout()
        self.canvas.draw()
        self._chart_dirty = False
        self._update_chart_min_label()

    def _update_chart_min_label(self):
        """Visa lägsta värdet för varje synlig Kvar-kurva under grafen.
        Anropas bara vid render eller visibility-change, inte vid mus-rörelse."""
        for w in self.chart_min_frame.winfo_children():
            w.destroy()
        if not self.calc or not self.calc.yearly:
            return
        states = [v.get() for v in self.app.show_kvar_vars]
        kvar_attrs = ('kvar_1', 'kvar_2', 'kvar_3')
        shown_any = False
        for k_idx, attr in enumerate(kvar_attrs):
            if not states[k_idx]:
                continue
            vals = [getattr(y, attr) for y in self.calc.yearly]
            if not vals:
                continue
            min_v = min(vals)
            if not shown_any:
                tk.Label(
                    self.chart_min_frame, text='Lägsta värde: ',
                    font=('TkDefaultFont', 9), fg='#555',
                ).pack(side='left')
            else:
                tk.Label(
                    self.chart_min_frame, text='  |  ',
                    font=('TkDefaultFont', 9), fg='#555',
                ).pack(side='left')
            tk.Label(
                self.chart_min_frame, text='■',
                font=('TkDefaultFont', 10), fg=KVAR_COLORS[k_idx],
            ).pack(side='left')
            tk.Label(
                self.chart_min_frame,
                text=f' {KVAR_LABELS[k_idx]}: {fmt_kr(min_v)} kr',
                font=('TkDefaultFont', 9), fg='#555',
            ).pack(side='left')
            shown_any = True

    def on_export_pdf(self):
        if not self.parsed or not self.calc:
            messagebox.showerror("Fel", "Tolka data först.")
            return
        # Säkerställ att diagrammet är uppdaterat innan det embed:as i PDF:en
        self.ensure_chart_rendered()
        plan_name = self.parsed.plan_name or 'pensionsplan'
        default_filename = ''.join(
            c if c.isalnum() or c in ' _-' else '_' for c in plan_name
        ) + '.pdf'
        last_dir = self.app._last_pdf_dir
        filename = filedialog.asksaveasfilename(
            defaultextension='.pdf',
            filetypes=[('PDF', '*.pdf')],
            initialfile=default_filename,
            initialdir=last_dir if last_dir and os.path.isdir(last_dir) else None,
        )
        if not filename:
            return
        try:
            sparande = self.app.get_sparande() or 0.0
            brackets = self.app.get_brackets() or []
            export_to_pdf(
                filename, plan_name, sparande, brackets,
                self.parsed, self.calc, self.fig,
            )
            self.app._last_pdf_dir = os.path.dirname(filename)
            self.app._remember_state()
            if messagebox.askyesno(
                "Klar",
                f"PDF sparad:\n{filename}\n\nÖppna med standardprogram?",
            ):
                _open_with_default_app(filename)
        except Exception as e:
            messagebox.showerror("Fel vid PDF-export", str(e))
