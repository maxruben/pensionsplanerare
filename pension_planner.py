"""Pension Planner — fristående GUI-app för pensionsplanering.

Klistra in text från minpension.se, justera variabler live, exportera PDF.
"""

import argparse
import json
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import matplotlib
matplotlib.use('TkAgg')

import app_common
import backup
import calc
from app_common import (
    COLUMN_DESCRIPTIONS, DEFAULT_BRACKETS, KVAR_LABELS, NO_PLAN_TEXT,
    NUM_COST_SETS, _app_dir,
)
from calc import (
    DEFAULT_END_AGE, MAX_END_AGE, MIN_END_AGE, _dict_to_parsed_plan,
    _parsed_plan_to_dict,
)
from compare_window import CompareWindow
from parsing import parse_minpension_text
from plan_tab import PlanTab
from suggest_window import SuggestPlanWindow
from ui_common import (
    _Tooltip, _geometry_on_some_monitor, _move_to_display,
    _open_with_default_app, _print_monitor_list, center_dialog_on_parent,
)


def _rename_plan_in_text(text: str, old_name: str, new_name: str) -> str:
    """Byt plannamnet i klistrad minpension-text. Namnet är första icke-tomma,
    icke-numeriska raden ovanför 'Skapad ...' — samma regel som parsern."""
    lines = text.split('\n')
    stripped = [l.replace('\r', '').strip() for l in lines]
    for i, line in enumerate(stripped):
        if line.startswith('Skapad '):
            for j in range(i - 1, max(i - 10, 0), -1):
                if stripped[j] and not stripped[j].isdigit():
                    if stripped[j] == old_name:
                        lines[j] = lines[j].replace(old_name, new_name, 1)
                    return '\n'.join(lines)
            break
    return '\n'.join(lines)

# Versionen är v{VERSION_MAJOR}.<n>.0, där n = antal commits i repot plus
# VERSION_COUNT_OFFSET. Förskjutningen gör att numreringen fortsätter efter
# v1.2.0, den sista versionen före det här repot — första committen här är
# v1.3.0. bump_version.py läser samma två konstanter.
VERSION_MAJOR = 1
VERSION_COUNT_OFFSET = 2
# Fallback som används när git inte är tillgängligt (typ vid .exe-körning).
# Uppdatera innan en .exe-build via "python bump_version.py".
FALLBACK_VERSION = 'v1.0.0'
FALLBACK_SHA = '0000000'
FALLBACK_DATE = '2026-11-17'


def get_app_version():
    """Returnerar (version_str, sha, commit_date, runtime_kind).

    Hämtar från git om möjligt (för .py-körning). Saknas git (källkod
    nedladdad som zip) används commit-id/datum som git skrivit in i
    archive_version.py via export-subst. .exe använder FALLBACK_*.
    Versionen är v<VERSION_MAJOR>.<antal commits + VERSION_COUNT_OFFSET>.0.
    runtime_kind är 'exe' om appen körs som PyInstaller-bundle, annars 'py'.
    commit_date är ISO-datum (YYYY-MM-DD) för HEAD-committen.
    """
    runtime_kind = 'exe' if getattr(sys, 'frozen', False) else 'py'
    if runtime_kind == 'py':
        try:
            import subprocess
            # Under pythonw.exe är parent-processens stdin/stdout/stderr None.
            # Om subprocess ärver dem kan git hänga för alltid på Windows. Sätt
            # ALLA explicit + CREATE_NO_WINDOW så inget konsol-fönster blinkar.
            creationflags = 0
            if sys.platform == 'win32':
                creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            kw = {
                'cwd': _app_dir(),
                'stdin': subprocess.DEVNULL,
                'stderr': subprocess.DEVNULL,
                'text': True,
                'creationflags': creationflags,
                'timeout': 3,
            }
            count = int(subprocess.check_output(
                ['git', 'rev-list', '--count', 'HEAD'], **kw,
            ).strip()) + VERSION_COUNT_OFFSET
            sha = subprocess.check_output(
                ['git', 'rev-parse', '--short', 'HEAD'], **kw,
            ).strip()
            commit_date = subprocess.check_output(
                ['git', 'show', '-s', '--format=%cs', 'HEAD'], **kw,
            ).strip()
            return (f'v{VERSION_MAJOR}.{count}.0', sha, commit_date,
                    runtime_kind)
        except Exception:
            pass
        # Ingen git — källkod nedladdad som zip från GitHub? Då har git
        # skrivit in commit-id och datum via export-subst.
        try:
            from archive_version import archive_info
            info = archive_info()
        except Exception:
            info = None
        if info:
            sha, commit_date, version = info
            return (version or f'(källkod {sha})', sha, commit_date, 'py-zip')
        return ('(okänd version)', FALLBACK_SHA, FALLBACK_DATE, runtime_kind)
    return FALLBACK_VERSION, FALLBACK_SHA, FALLBACK_DATE, runtime_kind


class PensionPlannerApp:
    """Huvudfönster med globala inställningar (Sparande, brytpunkter) och fliknotebook."""

    def __init__(self, root: tk.Tk):
        self.root = root
        # Versionen läses från git (.py) eller fallback (.exe) — används i titel + Om
        self._app_version = get_app_version()
        self.root.title(f"Pension Planner {self._app_version[0]}")
        # Återställ senast använd fönsterstorlek (sätts efter state-läsning nedan)
        self.root.geometry("1800x950")
        self.tabs = []

        # Globala state-variabler
        self.sparande_var = tk.StringVar(value="400000")
        # Tillväxt på kvarvarande sparande (compounderas månadsvis)
        self.growth_enabled_var = tk.BooleanVar(value=False)
        self.growth_pct_var = tk.StringVar(value="0.0")
        # Simuleringsmodell: 'Månadsvis' = diff+ränta per månad,
        # 'Årsvis' = diff vid årets slut (ränta fortfarande månadsvis)
        self.growth_mode_var = tk.StringVar(value='Månadsvis')
        # "Räkna till ålder": simuleringen slutar året personen fyller detta
        self.end_age_var = tk.StringVar(value=str(DEFAULT_END_AGE))
        self.end_age_var.trace_add('write', self._sync_end_age)
        self.age_vars = [tk.StringVar(value=str(age)) for age, _ in DEFAULT_BRACKETS]
        self.cost_sets = [
            [tk.StringVar(value=str(c)) for _, c in DEFAULT_BRACKETS]
            for _ in range(NUM_COST_SETS)
        ]
        self.active_set_var = tk.IntVar(value=0)
        self.bracket_entries = []
        # Visa/dölj Kvar #1/#2/#3 i diagrammet — globalt för alla flikar
        self.show_kvar_vars = [tk.BooleanVar(value=True) for _ in range(3)]

        # Dirty-tracking för osparade ändringar
        self._settings_dirty = False
        self._plans_dirty = False
        self._suppress_dirty = True  # under init undertryckts dirty-flaggor
        # Omräkning: chunked + generation-counter (ny ändring → ny gen → äldre avbryts)
        self._recalc_gen = 0
        # Scroll-synk mellan flikar: minns vilken år/månad som visas överst
        self._prev_tab_frame = None
        self._scroll_yearly = None   # year eller None
        self._current_file = None  # sökväg till senast öppnad/sparad fil
        self._compare_state = {}  # {plans: [namn], show_kvar: [bool, bool, bool]}
        self._compare_window = None  # öppet jämför-fönster (eller None)
        self._compare_window_geometry = None  # senaste geometri "WxH+X+Y"
        self._suggest_window = None  # öppet Föreslå plan-fönster (eller None)
        self._closed_tabs = []  # LIFO-stack med save-entries för Ångra stängning
        self._initial_load_in_progress = False  # skippa chart-render under filladd
        self._minpension_wizard = None  # öppen scraper-wizard (eller None)
        self._insurance_income_window = None  # öppen inkomst-vy (eller None)
        self._insurance_income_window_geometry = None  # senaste geometri
        self._monthly_window = None  # öppet Månadsvis detalj-fönster (eller None)
        self._monthly_window_geometry = None
        self._minpension_wizard_geometry = None  # senaste wizard-geometri
        self._expense_window = None  # öppet utgifts-fönster (eller None)
        self._expense_window_geometry = None  # senaste geometri
        self._expense_categories = None  # utgiftskategorier (list) eller None
        # Härledningsregler för Set 2-5: index-parallell med cost_sets.
        # None = manuell, annars {'mode': 'kr'|'pct', 'value': float}
        # där value är delta kr eller multiplikator (t.ex. 1.02 för +2%).
        self._derive_rules = [None] * NUM_COST_SETS

        # Läs state-filen tidigt så preferenser kan tillämpas i UI-bygget
        try:
            with open(app_common.STATE_FILE, 'r', encoding='utf-8') as f:
                _init_state = json.load(f)
        except Exception:
            _init_state = {}
        # Expert: visa tillämpnings-kontroll i Sparande-rutan?
        self.expert_growth_mode_visible_var = tk.BooleanVar(
            value=bool(_init_state.get('expert_growth_mode_visible', False)),
        )
        # Senast använda mappar för Spara som / Exportera PDF
        self._last_save_dir = _init_state.get('last_save_dir') or None
        self._last_pdf_dir = _init_state.get('last_pdf_dir') or None
        # Återställ huvudfönstrets geometri om sparad
        # _main_position_restored: True om även positionen återställdes
        # (main() låter då inte --display flytta fönstret).
        self._main_position_restored = False
        saved_geom = _init_state.get('main_window_geometry')
        if isinstance(saved_geom, str) and 'x' in saved_geom:
            try:
                if _geometry_on_some_monitor(saved_geom):
                    self.root.geometry(saved_geom)
                    self._main_position_restored = True
                else:
                    # Skärmen finns inte längre: behåll storleken, låt
                    # positionen bli standard (eller --display)
                    self.root.geometry(saved_geom.split('+', 1)[0])
            except tk.TclError:
                pass
        # Återställ inkomst-vyns geometri (tillämpas när vyn öppnas)
        inc_geom = _init_state.get('insurance_income_window_geometry')
        if isinstance(inc_geom, str) and 'x' in inc_geom:
            self._insurance_income_window_geometry = inc_geom
        # Återställ Månadsvis detalj-fönstrets geometri
        mon_geom = _init_state.get('monthly_window_geometry')
        if isinstance(mon_geom, str) and 'x' in mon_geom:
            self._monthly_window_geometry = mon_geom
        # Återställ wizard-fönstrets geometri (tillämpas när wizarden öppnas)
        wiz_geom = _init_state.get('minpension_wizard_geometry')
        if isinstance(wiz_geom, str) and 'x' in wiz_geom:
            self._minpension_wizard_geometry = wiz_geom
        # Återställ utgifts-fönstrets geometri
        exp_geom = _init_state.get('expense_window_geometry')
        if isinstance(exp_geom, str) and 'x' in exp_geom:
            self._expense_window_geometry = exp_geom
        # Utgiftskategorier laddas per dokument (plan-JSON), inte här

        # Registrera validering för numeriska Entry-fält (tillåter tomma eller bara siffror)
        self._digits_only_vcmd = (self.root.register(self._validate_digits), '%P')
        # Validering för procent (siffror + max en decimal, max 99.9)
        self._percent_vcmd = (self.root.register(self._validate_percent), '%P')

        _startup_log('build_menu')
        self._build_menu()
        _startup_log('build_layout')
        self._build_layout()
        _startup_log('setup_traces')
        self._setup_traces()
        _startup_log('try_auto_load')
        if not self._try_auto_load():
            _startup_log('add_tab (no auto-load)')
            # Ingen fil att återöppna (t.ex. första starten): utgå från
            # grundinställningarna i demo-filen så att en plan som hämtas
            # direkt får samma sparande, utgifter m.m. som demo-planerna.
            self._apply_default_settings()
            self.add_tab()  # första planen om ingen fil kunde laddas
        _startup_log('update_set1_lock')
        # Justera Set 1-lock efter att både layout och ev. fil-laddning körts
        self._update_set1_lock_state()
        self._update_set_diff_labels()
        _startup_log('init done')

        # <<Modified>>-events från Text-widgeten kan vara köade och fyra först efter
        # __init__. Vi defererar dirty-rensningen tills alla idle-events processats.
        self.root.after_idle(self._finish_init)

    def _finish_init(self):
        self._suppress_dirty = False
        self._settings_dirty = False
        self._plans_dirty = False
        for tab in self.tabs:
            tab.paste_text.edit_modified(False)
        self._update_window_title()
        self.root.protocol('WM_DELETE_WINDOW', self._on_close)

    def _mark_settings_dirty(self):
        if not self._suppress_dirty:
            self._settings_dirty = True
            self._update_window_title()

    def _update_window_title(self):
        """Uppdatera fönstertiteln med filnamn + dirty-markering (*)."""
        version_str = self._app_version[0]
        dirty = self._settings_dirty or self._plans_dirty
        base = f"Pension Planner {version_str}"
        if self._current_file:
            name = os.path.basename(self._current_file)
            if name.lower().endswith('.json'):
                name = name[:-5]
            title = f"{name}{'*' if dirty else ''} — {base}"
        else:
            title = f"{base}{' *' if dirty else ''}"
        self.root.title(title)

    @staticmethod
    def _validate_digits(new_value: str) -> bool:
        """Tillåt bara tomma eller helt numeriska värden i Entry-fält."""
        return new_value == '' or new_value.isdigit()

    @staticmethod
    def _validate_percent(new_value: str) -> bool:
        """Tillåt tomt, siffror, eller siffror med max en decimal (punkt/komma)."""
        if new_value == '':
            return True
        s = new_value.replace(',', '.')
        if s.count('.') > 1:
            return False
        try:
            float(s)
        except ValueError:
            return False
        # Max en decimal
        if '.' in s and len(s.split('.', 1)[1]) > 1:
            return False
        return True

    def _mark_plans_dirty(self):
        if not self._suppress_dirty:
            self._plans_dirty = True
            self._update_window_title()

    def old_plan_name_for(self, tab) -> str:
        """Namnet en plan får när den behålls som gammal version vid en ny
        hämtning: plannamnet plus hämtningsdatum, t.ex.
        '2027-01 plan (hämtad 2026-10-16)'. Saknas hämtningsdatum används
        '(gammal)'. Löpnummer läggs till om namnet redan är upptaget."""
        name = tab.parsed.plan_name
        fetched_date = (tab.fetched_at or '')[:10]
        if fetched_date:
            base = f'{name} (hämtad {fetched_date})'
        else:
            base = f'{name} (gammal)'
        taken = {t.parsed.plan_name for t in self.tabs if t.parsed}
        new_name = base
        n = 2
        while new_name in taken:
            new_name = f'{base} #{n}'
            n += 1
        return new_name

    def rename_plan_as_old(self, tab) -> str:
        """Döp om planen i fliken till old_plan_name_for(tab) så att en ny
        hämtning av samma plan kan läggas bredvid i stället för att skriva
        över den. Hämtningsdatumet behålls. Returnerar det nya namnet."""
        old_name = tab.parsed.plan_name
        new_name = self.old_plan_name_for(tab)
        text = tab.paste_text.get('1.0', 'end-1c')
        renamed = _rename_plan_in_text(text, old_name, new_name)
        try:
            text_has_name = (
                parse_minpension_text(renamed).plan_name == new_name
            )
        except Exception:
            text_has_name = False
        if text_has_name:
            fetched_at = tab.fetched_at
            tab.paste_text.delete('1.0', 'end')
            tab.paste_text.insert('1.0', renamed)
            tab.on_parse()
            tab.fetched_at = fetched_at
        else:
            # Planen ligger inte som minpension-text (t.ex. demo- eller
            # simulerad plan) — namnet finns bara i den tolkade planen
            tab.parsed.plan_name = new_name
            tab._update_tab_text(new_name)
        self._mark_plans_dirty()
        return new_name

    def move_tab(self, tab, index: int):
        """Flytta en flik till given position bland plan-flikarna."""
        self.tabs.remove(tab)
        self.tabs.insert(index, tab)
        self.notebook.insert(index, tab.frame)
        self._mark_plans_dirty()

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        self.file_menu = tk.Menu(
            menubar, tearoff=False,
            postcommand=self._update_file_menu_state,
        )
        self.file_menu.add_command(label="Ny", command=self._new_document)
        self.file_menu.add_command(label="Stäng", command=self._close_document)
        self.file_menu.add_command(label="Öppna...", command=self.on_load)
        self.file_menu.add_command(
            label="Öppna säkerhetskopia...", command=self.on_open_backup,
        )
        self.file_menu.add_command(label="Spara", command=self.on_save_quick)
        self.file_menu.add_command(label="Spara som...", command=self.on_save_as)
        self.file_menu.add_separator()
        self.file_menu.add_command(label="Stäng plan", command=self._close_current_tab)
        self.file_menu.add_command(
            label="Ångra stängning",
            accelerator='Ctrl+Shift+T',
            command=self._undo_close_tab,
        )
        self._undo_close_menu_index = self.file_menu.index('end')
        self.file_menu.add_separator()
        self.file_menu.add_command(label="Om...", command=self._show_about)
        self.file_menu.add_separator()
        self.file_menu.add_command(label="Avsluta", command=self._on_close)
        menubar.add_cascade(label="Arkiv", menu=self.file_menu)

        self.view_menu = tk.Menu(menubar, tearoff=False)
        self.view_menu.add_command(
            label="Jämför planer...", command=self._open_compare_window,
        )
        self.view_menu.add_command(
            label="Inkomst per försäkring...", command=self._open_income_window,
        )
        self.view_menu.add_command(
            label="Utgifts-detaljer...", command=self._open_expense_window,
        )
        menubar.add_cascade(label="Vy", menu=self.view_menu)

        self.tools_menu = tk.Menu(menubar, tearoff=False)
        self.tools_menu.add_command(
            label="Hämta från minpension.se...",
            command=self._open_minpension_wizard,
        )
        self.tools_menu.add_command(
            label="Klistra in kopierad text från minpension.se...",
            command=self._open_paste_dialog,
        )
        self.tools_menu.add_command(
            label="🎯 Planera uttag (Föreslå/Manuellt)...",
            command=self._open_suggest_window,
        )
        menubar.add_cascade(label="Verktyg", menu=self.tools_menu)

        self.expert_menu = tk.Menu(menubar, tearoff=False)
        self.expert_menu.add_checkbutton(
            label="Tillämpning av tillväxt (årsvis/månadsvis)",
            variable=self.expert_growth_mode_visible_var,
            command=self._on_toggle_growth_mode_visibility,
        )
        menubar.add_cascade(label="Expert", menu=self.expert_menu)

        # Hjälp-meny: en post per H2-sektion i README.md
        self.help_menu = tk.Menu(menubar, tearoff=False)
        try:
            for title in self._parse_readme_h2_sections():
                self.help_menu.add_command(
                    label=title,
                    command=lambda t=title: self._open_help_viewer(t),
                )
            self.help_menu.add_separator()
        except OSError:
            pass
        self.help_menu.add_command(
            label='Hela README...',
            command=lambda: self._open_help_viewer(None),
        )
        menubar.add_cascade(label="Hjälp", menu=self.help_menu)
        self._help_viewer = None
        self._help_viewer_marks = {}

        self.root.config(menu=menubar)
        # Global genväg för Ångra stängning
        self.root.bind_all('<Control-Shift-T>',
                           lambda e: self._undo_close_tab())
        self.root.bind_all('<Control-Shift-t>',
                           lambda e: self._undo_close_tab())
        self._update_undo_close_menu_state()

    def _update_file_menu_state(self):
        tab = self._current_tab()
        can_close = True
        if len(self.tabs) <= 1 and tab is not None:
            text = tab.paste_text.get('1.0', 'end').strip()
            if tab.parsed is None and not text:
                can_close = False
        try:
            self.file_menu.entryconfigure(
                "Stäng plan", state=('normal' if can_close else 'disabled'),
            )
        except tk.TclError:
            pass

    def _current_tab(self):
        selected = self.notebook.select()
        if not selected:
            return None
        for tab in self.tabs:
            if str(tab.frame) == selected:
                return tab
        return None

    def _on_tab_changed(self, event):
        """När användaren byter flik: spara förgående flikens scroll, applicera på ny."""
        new_selected = self.notebook.select()
        # Spara scroll från förgående flik
        if self._prev_tab_frame and self._prev_tab_frame != new_selected:
            prev = next(
                (t for t in self.tabs if str(t.frame) == self._prev_tab_frame),
                None,
            )
            if prev:
                self._save_scroll(prev)
        # Applicera på nya fliken (efter att UI hunnit rendera)
        new = next(
            (t for t in self.tabs if str(t.frame) == new_selected),
            None,
        )
        if new:
            # Rita diagrammet om det är dirty (lazy-rendering)
            new.ensure_chart_rendered()
            self.root.after_idle(lambda t=new: self._apply_scroll(t))
            # Uppdatera Inkomst per försäkring-vyn om den är öppen
            if (self._insurance_income_window is not None
                    and self._insurance_income_window.tab is not new):
                try:
                    self._insurance_income_window.refresh_for_tab(new)
                except tk.TclError:
                    self._insurance_income_window = None
            self._refresh_monthly_window(new)
        self._prev_tab_frame = new_selected
        self._update_active_plan_label()

    def _save_scroll(self, tab):
        """Spara översta synliga år i flikens årstabell."""
        children = tab.result_tree.get_children()
        if children:
            first_frac = tab.result_tree.yview()[0]
            idx = max(0, min(len(children) - 1, int(first_frac * len(children))))
            values = tab.result_tree.item(children[idx], 'values')
            if values:
                try:
                    self._scroll_yearly = int(values[0])  # year är första data-kolumnen
                except (ValueError, TypeError):
                    pass

    def _apply_scroll(self, tab):
        """Scrolla flikens årstabell så samma år hamnar i topp."""
        if self._scroll_yearly is not None:
            y = self._scroll_yearly
            children = tab.result_tree.get_children()
            for i, child_id in enumerate(children):
                values = tab.result_tree.item(child_id, 'values')
                if not values:
                    continue
                try:
                    if int(values[0]) == y:
                        tab.result_tree.yview_moveto(
                            i / len(children) if children else 0,
                        )
                        break
                except (ValueError, TypeError):
                    continue

    def _on_toggle_growth_mode_visibility(self):
        """Expert-meny: visa/dölj 'Tillämpning'-raden och räkna om."""
        visible = self.expert_growth_mode_visible_var.get()
        if visible:
            self._growth_mode_row.pack(pady=(2, 0), fill='x')
        else:
            self._growth_mode_row.pack_forget()
        self._remember_state()
        # När raden döljs/visas kan get_growth_mode() byta värde → räkna om
        self._start_recalc()

    def _open_income_window(self):
        """Öppna 'Inkomst per försäkring'-vyn för aktiv flik. Om vyn redan är
        öppen — uppdatera den till aktiv flik istället för att öppna en ny."""
        tab = self._current_tab()
        if tab is None:
            messagebox.showinfo(
                "Ingen plan vald", "Välj en plan-flik först.",
                parent=self.root,
            )
            return
        if self._insurance_income_window is not None:
            try:
                if self._insurance_income_window.tab is not tab:
                    self._insurance_income_window.refresh_for_tab(tab)
                self._insurance_income_window.top.lift()
                self._insurance_income_window.top.focus_force()
                return
            except tk.TclError:
                self._insurance_income_window = None
        try:
            from insurance_income_window import InsuranceIncomeWindow
        except ImportError as e:
            messagebox.showerror(
                "Modul saknas",
                f"Kunde inte ladda insurance_income_window: {e}",
                parent=self.root,
            )
            return
        self._insurance_income_window = InsuranceIncomeWindow(self, tab)

    def _open_monthly_window(self):
        """Öppna 'Månadsvis detalj' för aktiv flik, eller lyft det befintliga."""
        tab = self._current_tab()
        if tab is None:
            messagebox.showinfo(
                "Ingen plan vald", "Välj en plan-flik först.",
                parent=self.root,
            )
            return
        if self._monthly_window is not None:
            try:
                if self._monthly_window.tab is not tab:
                    self._monthly_window.refresh_for_tab(tab)
                self._monthly_window.top.deiconify()
                self._monthly_window.top.lift()
                self._monthly_window.top.focus_force()
                return
            except tk.TclError:
                self._monthly_window = None
        try:
            from monthly_detail_window import MonthlyDetailWindow
        except ImportError as e:
            messagebox.showerror(
                "Modul saknas",
                f"Kunde inte ladda monthly_detail_window: {e}",
                parent=self.root,
            )
            return
        self._monthly_window = MonthlyDetailWindow(self, tab)

    def _refresh_monthly_window(self, tab):
        """Uppdatera Månadsvis detalj-fönstret om det är öppet och `tab` är
        den aktiva fliken (fönstret visar alltid aktiv plan)."""
        win = getattr(self, '_monthly_window', None)
        if win is None or tab is not self._current_tab():
            return
        try:
            win.refresh_for_tab(tab)
        except tk.TclError:
            self._monthly_window = None

    def _open_expense_window(self):
        """Öppna 'Utgifts-detaljer'-fönstret eller lyft det befintliga."""
        if self._expense_window is not None:
            try:
                self._expense_window.top.lift()
                self._expense_window.top.focus_force()
                return
            except tk.TclError:
                self._expense_window = None
        try:
            from expense_window import ExpenseWindow
        except ImportError as e:
            messagebox.showerror(
                "Modul saknas",
                f"Kunde inte ladda expense_window: {e}",
                parent=self.root,
            )
            return
        self._expense_window = ExpenseWindow(self)

    def _expenses_model_active(self) -> bool:
        """Utgifts-modellen är aktiv om det finns minst en kategori."""
        cats = self._expense_categories
        return isinstance(cats, list) and len(cats) > 0

    def _update_set1_from_expenses(self):
        """Räkna summan per åldersspann (kr/mån) och skriv till Set 1-fälten."""
        if not self._expenses_model_active():
            return
        n = min(len(self.age_vars), len(self.cost_sets[0]))
        totals = [0.0] * n
        for cat in self._expense_categories:
            for item in (cat.get('items') or []):
                amounts = item.get('amounts') or []
                period = item.get('period', 'månad')
                for j in range(n):
                    a = amounts[j] if j < len(amounts) else 0
                    if not a:
                        continue
                    if period == 'år':
                        totals[j] += a / 12.0
                    else:
                        totals[j] += a
        # Skriv utan att markera dokumentet dirty av just detta
        prev = self._suppress_dirty
        self._suppress_dirty = True
        try:
            for j in range(n):
                self.cost_sets[0][j].set(str(int(round(totals[j]))))
        finally:
            self._suppress_dirty = prev

    def _update_set1_lock_state(self):
        """Grå-låser Set 1-fält och radioknappstext när utgifts-modellen är aktiv."""
        locked = self._expenses_model_active()
        state = 'readonly' if locked else 'normal'
        if hasattr(self, 'bracket_entries'):
            for row in self.bracket_entries:
                # row = [age_entry, set0_entry, set1_entry, ...]
                if len(row) >= 2:
                    try:
                        row[1].configure(state=state)
                    except tk.TclError:
                        pass
        if hasattr(self, '_radio_buttons') and self._radio_buttons:
            try:
                self._radio_buttons[0].configure(
                    text='Set 1 🔒' if locked else 'Set 1',
                )
            except tk.TclError:
                pass

    def _on_expenses_changed(self, trigger_recalc: bool = True):
        """Kallas när expense_categories ändrats — sync + lås + recalc."""
        self._update_set1_from_expenses()
        self._apply_derive_rules()  # ripple till Set 2-5 med lagrade regler
        self._update_set1_lock_state()
        self._update_set_diff_labels()
        self._mark_settings_dirty()
        if trigger_recalc:
            self._start_recalc()

    def _open_paste_dialog(self):
        """Fristående dialog för att klistra in kopierad text från
        minpension.se. Ingen flik påverkas förrän användaren trycker Spara —
        då läggs planen i en ny flik (eller ersätter en flik med samma
        plannamn om användaren väljer det)."""
        existing = getattr(self, '_paste_dialog', None)
        if existing is not None:
            try:
                existing.deiconify()
                existing.lift()
                existing.focus_force()
                return
            except tk.TclError:
                self._paste_dialog = None

        dlg = tk.Toplevel(self.root)
        dlg.withdraw()  # visas först när allt är byggt och storleken satt
        dlg.title('Klistra in text från minpension.se')
        dlg.minsize(400, 300)

        frm = ttk.Frame(dlg, padding=8)
        frm.pack(fill='both', expand=True)
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(1, weight=1)

        ttk.Label(
            frm,
            text=(
                'Logga in på minpension.se, öppna en uttagsplan, markera allt '
                '(Ctrl+A), kopiera (Ctrl+C) och klistra in här (Ctrl+V eller '
                'högerklick). Tryck sedan Spara — planen läggs i en ny flik.'
                '\n\n'
                'Expandera raderna Privat pension, Tjänstepension och Allmän '
                'pension på sidan innan du kopierar, så att beloppen per '
                'försäkring syns. Annars fungerar inte Inkomst per försäkring '
                'som tänkt.'
            ),
            wraplength=680, foreground='#555', justify='left',
        ).grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 6))

        text = tk.Text(
            frm, height=18, wrap='word', width=80,
            bd=1, relief='solid', highlightthickness=0,
        )
        text.grid(row=1, column=0, sticky='nsew')
        vsb = ttk.Scrollbar(frm, orient='vertical', command=text.yview)
        text.configure(yscrollcommand=vsb.set)
        vsb.grid(row=1, column=1, sticky='ns')

        info_var = tk.StringVar(value='')
        info_label = ttk.Label(frm, textvariable=info_var, foreground='#555')
        info_label.grid(row=2, column=0, columnspan=2, sticky='w', pady=(6, 0))

        def _parse_current():
            content = text.get('1.0', 'end-1c')
            if not content.strip():
                return content, None
            try:
                parsed = parse_minpension_text(content)
            except Exception:
                return content, None
            if not parsed.insurances and not parsed.breakpoints:
                return content, None
            return content, parsed

        def _refresh_info(_evt=None):
            if not text.edit_modified():
                return
            text.edit_modified(False)
            content, parsed = _parse_current()
            if not content.strip():
                info_var.set('')
                save_btn.state(['disabled'])
            elif parsed is None:
                info_var.set('Texten kunde inte tolkas som en uttagsplan.')
                info_label.configure(foreground='#a00')
                save_btn.state(['disabled'])
            else:
                info_var.set(
                    f'Tolkad plan: {parsed.plan_name or "<utan namn>"}  ·  '
                    f'{len(parsed.insurances)} försäkringar'
                )
                info_label.configure(foreground='#080')
                save_btn.state(['!disabled'])
        text.bind('<<Modified>>', _refresh_info)

        def _select_all(_evt=None):
            text.tag_add('sel', '1.0', 'end-1c')
            text.mark_set('insert', '1.0')
            return 'break'
        text.bind('<Control-a>', _select_all)
        text.bind('<Control-A>', _select_all)
        # Ny inklistring ersätter befintlig text (läggs inte till efter den)
        text.bind('<<Paste>>', lambda e: text.delete('1.0', 'end'), add='+')
        menu = tk.Menu(dlg, tearoff=False)
        menu.add_command(
            label='Klistra in',
            command=lambda: text.event_generate('<<Paste>>'),
        )

        def _show_menu(event):
            text.focus_set()
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        text.bind('<Button-3>', _show_menu)

        def _close():
            self._paste_dialog = None
            try:
                dlg.destroy()
            except tk.TclError:
                pass

        def _save():
            content, parsed = _parse_current()
            if parsed is None:
                messagebox.showwarning(
                    'Klistra in',
                    'Texten kunde inte tolkas som en uttagsplan.',
                    parent=dlg,
                )
                return
            if self._save_pasted_plan(content, parsed, parent=dlg):
                _close()

        btn_row = ttk.Frame(frm)
        btn_row.grid(row=3, column=0, columnspan=2, sticky='ew', pady=(8, 0))
        ttk.Button(
            btn_row, text='Rensa',
            command=lambda: (text.delete('1.0', 'end'),
                             text.edit_modified(True)),
        ).pack(side='left')
        ttk.Button(btn_row, text='Stäng', command=_close).pack(
            side='right', padx=(6, 0),
        )
        save_btn = ttk.Button(btn_row, text='Spara', command=_save)
        save_btn.pack(side='right')
        save_btn.state(['disabled'])
        dlg.protocol('WM_DELETE_WINDOW', _close)

        dlg.update_idletasks()
        self.root.update_idletasks()
        px = self.root.winfo_rootx()
        py = self.root.winfo_rooty()
        pw = self.root.winfo_width()
        ph = self.root.winfo_height()
        w, h = 720, 500
        dlg.geometry(f'{w}x{h}+{px + (pw - w) // 2}+{py + (ph - h) // 2}')
        dlg.deiconify()
        dlg.lift()
        text.focus_set()
        self._paste_dialog = dlg

    def _ask_overwrite_or_new(self, name, new_name, parent=None):
        """Modal fråga när plannamnet redan finns i en flik. Returnerar
        True (skriv över), False (lägg in som ny plan) eller None (avbryt)."""
        owner = parent or self.root
        dlg = tk.Toplevel(owner)
        dlg.withdraw()
        dlg.title('Planen finns redan')
        dlg.transient(owner)
        dlg.resizable(False, False)
        result = [None]

        frm = ttk.Frame(dlg, padding=14)
        frm.pack(fill='both', expand=True)
        ttk.Label(
            frm,
            text=(
                f'Planen "{name}" finns redan i en flik.\n\n'
                f'Vill du skriva över planen i den fliken, eller lägga in '
                f'den som ny plan "{new_name}"?'
            ),
            wraplength=420, justify='left',
        ).pack(anchor='w')

        def _choose(value):
            result[0] = value
            dlg.destroy()

        btn_row = ttk.Frame(frm)
        btn_row.pack(fill='x', pady=(14, 0))
        ttk.Button(
            btn_row, text='Avbryt', command=lambda: _choose(None),
        ).pack(side='right')
        ttk.Button(
            btn_row, text='Lägg in som ny plan',
            command=lambda: _choose(False),
        ).pack(side='right', padx=(0, 6))
        overwrite_btn = ttk.Button(
            btn_row, text='Skriv över', command=lambda: _choose(True),
        )
        overwrite_btn.pack(side='right', padx=(0, 6))
        dlg.protocol('WM_DELETE_WINDOW', lambda: _choose(None))
        dlg.bind('<Escape>', lambda e: _choose(None))

        dlg.update_idletasks()
        ox, oy = owner.winfo_rootx(), owner.winfo_rooty()
        ow, oh = owner.winfo_width(), owner.winfo_height()
        w, h = dlg.winfo_reqwidth(), dlg.winfo_reqheight()
        dlg.geometry(f'+{ox + (ow - w) // 2}+{oy + (oh - h) // 2}')
        dlg.deiconify()
        dlg.grab_set()
        overwrite_btn.focus_set()
        dlg.wait_window()
        return result[0]

    def _save_pasted_plan(self, content, parsed, parent=None) -> bool:
        """Lägg en inklistrad plan i en flik. Finns plannamnet redan i en
        annan flik får användaren välja: skriv över den fliken, eller lägg
        planen i en ny flik med löpnummer (' #2', ' #3', ...). Returnerar
        False om användaren avbröt."""
        name = parsed.plan_name
        target = None
        if name:
            match = next(
                (t for t in self.tabs
                 if t.parsed and t.parsed.plan_name == name),
                None,
            )
            if match is not None:
                taken = {
                    t.parsed.plan_name for t in self.tabs if t.parsed
                }
                n = 2
                while f'{name} #{n}' in taken:
                    n += 1
                new_name = f'{name} #{n}'
                answer = self._ask_overwrite_or_new(name, new_name, parent)
                if answer is None:
                    return False
                if answer:
                    target = match
                else:
                    content = _rename_plan_in_text(content, name, new_name)
        if target is None:
            # Återanvänd en tom flik om det finns en, annars ny flik
            def _is_empty(t):
                return t.parsed is None and (
                    t._placeholder_visible
                    or not t.paste_text.get('1.0', 'end-1c').strip()
                )
            cur = self._current_tab()
            if cur is not None and _is_empty(cur):
                target = cur
            else:
                target = next((t for t in self.tabs if _is_empty(t)), None)
            if target is None:
                target = self.add_tab(select=True)
        target._clear_paste_placeholder()
        target.paste_text.delete('1.0', 'end')
        target.paste_text.insert('1.0', content)
        target.on_parse()
        # Innehållet kommer nu från en inklistring, inte från wizarden
        target.fetched_at = None
        self._mark_plans_dirty()
        try:
            self.notebook.select(target.frame)
            self._update_active_plan_label()
        except (AttributeError, tk.TclError):
            pass
        return True

    def _open_minpension_wizard(self):
        """Öppna scraper-wizarden (eller höj befintlig)."""
        if self._minpension_wizard is not None:
            try:
                self._minpension_wizard.top.lift()
                self._minpension_wizard.top.focus_force()
                return
            except tk.TclError:
                self._minpension_wizard = None
        try:
            from minpension_wizard import MinpensionWizard
        except ImportError as e:
            messagebox.showerror(
                "Modul saknas",
                f"Kunde inte ladda minpension_wizard: {e}",
                parent=self.root,
            )
            return
        self._minpension_wizard = MinpensionWizard(self)

    def _show_about(self):
        """Visa Om-dialogen med version, git-sha, byggdatum och körningsläge."""
        version_str, sha, commit_date, runtime_kind = self._app_version
        runtime_label = {
            'exe': 'Fristående exe',
            'py': 'Python-script',
            'py-zip': 'Python-script (källkod nedladdad som zip)',
        }.get(runtime_kind, runtime_kind)
        msg = (
            f"Pension Planner {version_str}\n"
            f"Build (git): {sha}\n"
            f"Datum: {commit_date}\n"
            f"Körs som: {runtime_label}"
        )
        messagebox.showinfo("Om Pension Planner", msg, parent=self.root)

    def _parse_readme_h2_sections(self):
        """Läs README.md och returnera lista av H2-titlar (## Header)."""
        path = os.path.join(_app_dir(), 'README.md')
        titles = []
        with open(path, encoding='utf-8') as f:
            for line in f:
                if line.startswith('## '):
                    titles.append(line[3:].strip())
        return titles

    def _open_help_viewer(self, scroll_to=None):
        """Öppna Hjälp-fönster som visar README.md renderat. Om scroll_to
        anges, scrolla till motsvarande H2-sektion. Om läsaren visar en
        annan fil (t.ex. BERAKNINGAR.md) laddas README om först."""
        top = getattr(self, '_help_viewer', None)
        readme_path = os.path.join(_app_dir(), 'README.md')
        if top is not None:
            try:
                top.lift()
                top.focus_force()
                # Ladda README om läsaren visar annan fil
                current = getattr(self, '_help_viewer_current_file', None)
                if current != readme_path and os.path.exists(readme_path):
                    self._load_md_into_help_viewer(readme_path)
                    top.title('Hjälp — Pension Planner')
                if scroll_to:
                    self._help_viewer_scroll_to(scroll_to)
                return
            except tk.TclError:
                self._help_viewer = None

        top = tk.Toplevel(self.root)
        top.title('Hjälp — Pension Planner')
        top.geometry('900x700')
        top.protocol('WM_DELETE_WINDOW', self._close_help_viewer)
        self._help_viewer = top

        frame = ttk.Frame(top)
        frame.pack(fill='both', expand=True)
        txt = tk.Text(
            frame, wrap='word', font=('TkDefaultFont', 10),
            padx=12, pady=8, spacing1=1, spacing3=2, borderwidth=0,
        )
        txt.pack(side='left', fill='both', expand=True)
        scr = ttk.Scrollbar(frame, orient='vertical', command=txt.yview)
        scr.pack(side='right', fill='y')
        txt.config(yscrollcommand=scr.set)

        path = os.path.join(_app_dir(), 'README.md')
        try:
            with open(path, encoding='utf-8') as f:
                md = f.read()
        except OSError as e:
            txt.insert('1.0', f'Kan inte läsa README.md: {e}')
            txt.config(state='disabled')
            return
        self._help_viewer_marks = {}
        self._help_viewer_submarks = {}
        self._help_link_targets = {}
        self._help_viewer_images = []  # behåll PhotoImage-refs
        self._help_viewer_text = txt
        self._help_viewer_current_file = path
        self._render_markdown(txt, md)
        txt.config(state='disabled')
        # Högerklick → kontextmeny med alla H2-sektioner
        txt.bind('<Button-3>', self._show_help_context_menu)

        if scroll_to:
            self._help_viewer_scroll_to(scroll_to)

    def _close_help_viewer(self):
        try:
            self._help_viewer.destroy()
        except (tk.TclError, AttributeError):
            pass
        self._help_viewer = None
        self._help_viewer_marks = {}

    def _show_help_context_menu(self, event):
        """Högerklick i Hjälp-läsaren visar en meny med alla H2-sektioner
        + 'Tillbaka till Hjälp' när man är i annan fil än README."""
        menu = tk.Menu(self._help_viewer, tearoff=False)
        readme_path = os.path.join(_app_dir(), 'README.md')
        current = getattr(self, '_help_viewer_current_file', None)
        in_other_file = current is not None and current != readme_path

        # Överst: "Tillbaka till Hjälp" om vi är i annan fil
        if in_other_file:
            menu.add_command(
                label='← Tillbaka till Hjälp',
                command=self._go_back_to_readme,
            )
            menu.add_separator()

        if self._help_viewer_marks:
            menu.add_command(label='Gå till avsnitt:', state='disabled')
            menu.add_separator()
            for title in self._help_viewer_marks.keys():
                menu.add_command(
                    label=title,
                    command=lambda t=title: self._help_viewer_scroll_to(t),
                )
            menu.add_separator()
        menu.add_command(
            label='Överst',
            command=lambda: self._help_viewer_text.yview_moveto(0.0),
        )
        menu.add_separator()
        menu.add_command(
            label='Stäng läsare',
            command=self._close_help_viewer,
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return 'break'

    def _insert_help_image(self, txt, alt, path):
        """Ladda och rendera en bild i Hjälp-läsaren. Sökväg är relativ till
        projektroten (samma katalog som README.md)."""
        full_path = os.path.join(_app_dir(), path)
        if not os.path.exists(full_path):
            txt.insert('end', f'[Bild saknas: {path}]\n', 'italic')
            return
        try:
            from PIL import Image, ImageTk
        except ImportError:
            txt.insert('end', f'[Bild: {alt or path}]\n', 'italic')
            return
        try:
            img = Image.open(full_path)
            # Skala ner om bilden är bredare än läsarens rimliga max
            max_w = 820
            if img.width > max_w:
                ratio = max_w / img.width
                img = img.resize(
                    (max_w, int(img.height * ratio)), Image.LANCZOS,
                )
            photo = ImageTk.PhotoImage(img)
            self._help_viewer_images.append(photo)  # behåll ref!
            txt.insert('end', '\n')
            txt.image_create('end', image=photo)
            txt.insert('end', '\n')
            if alt:
                txt.insert('end', alt + '\n\n', 'italic')
            else:
                txt.insert('end', '\n')
        except Exception as e:
            txt.insert('end', f'[Kan inte visa bild {path}: {e}]\n', 'italic')

    def _on_help_link_click(self, target):
        """Klick på länk i Hjälp-läsaren. Hanterar:
        - #anchor    → scrollar inom dokumentet
        - http/https → öppnas i standardwebbläsaren
        - filväg.md  → laddas i samma läsare
        - annan fil  → öppnas med systemets standardapp"""
        if target.startswith('#'):
            self._help_viewer_scroll_to(target[1:])
            return
        if target.startswith(('http://', 'https://')):
            import webbrowser
            try:
                webbrowser.open(target)
            except Exception:
                pass
            return
        # Lokal fil relativt projektroten
        full = os.path.join(_app_dir(), target)
        if not os.path.exists(full):
            return
        if full.lower().endswith('.md'):
            self._load_md_into_help_viewer(full)
        else:
            try:
                _open_with_default_app(full)
            except Exception:
                pass

    def _load_md_into_help_viewer(self, md_path):
        """Ladda och rendera en annan markdown-fil i den befintliga
        Hjälp-läsaren."""
        try:
            with open(md_path, encoding='utf-8') as f:
                md = f.read()
        except OSError:
            return
        txt = self._help_viewer_text
        # Spara scroll-position för README innan vi laddar annan fil, så
        # "Tillbaka till Hjälp" kan återställa exakt läge
        readme_path = os.path.join(_app_dir(), 'README.md')
        current = getattr(self, '_help_viewer_current_file', None)
        if current == readme_path and md_path != readme_path:
            try:
                self._help_viewer_back_scroll = txt.yview()[0]
            except tk.TclError:
                self._help_viewer_back_scroll = 0.0
        try:
            self._help_viewer_marks = {}
            self._help_viewer_submarks = {}
            self._help_link_targets = {}
            self._help_viewer_images = []
            self._help_viewer_current_file = md_path
            txt.config(state='normal')
            txt.delete('1.0', 'end')
            self._render_markdown(txt, md)
            txt.config(state='disabled')
            fname = os.path.basename(md_path)
            self._help_viewer.title(f'Hjälp — {fname}')
            txt.yview_moveto(0.0)
        except tk.TclError:
            pass

    def _go_back_to_readme(self):
        """Ladda README i läsaren och återställ scroll-position från när
        användaren lämnade README."""
        readme_path = os.path.join(_app_dir(), 'README.md')
        if not os.path.exists(readme_path):
            return
        self._load_md_into_help_viewer(readme_path)
        try:
            self._help_viewer.title('Hjälp — Pension Planner')
            back = getattr(self, '_help_viewer_back_scroll', 0.0)
            self._help_viewer_text.yview_moveto(back)
        except tk.TclError:
            pass

    def _help_viewer_scroll_to(self, title):
        """Scrolla Hjälp-fönstret till angiven H2-sektion (eller anchor-slug)."""
        marks = self._help_viewer_marks
        mark = marks.get(title)
        if mark is None:
            # Prova som slug (t.ex. 'planera-uttag-fönstret')
            # _md_slug normaliserar även en färdig slug (GitHub-länkar har
            # dubbla bindestreck där rubriken har tankstreck)
            slug_title = self._md_slug(title)
            for key, m in marks.items():
                if self._md_slug(key) == slug_title:
                    mark = m
                    break
        if mark is None:
            # Underrubrik (H3) — nås bara via länkar i texten
            slug_title = self._md_slug(title)
            for key, m in getattr(self, '_help_viewer_submarks', {}).items():
                if self._md_slug(key) == slug_title:
                    mark = m
                    break
        if mark is None:
            return
        try:
            txt = self._help_viewer_text
            # yview(index) lägger rubrikens rad exakt överst. (En fraction
            # baserad på radnummer hamnar fel: rader är olika höga p.g.a.
            # bilder och radbrytning.)
            txt.update_idletasks()
            txt.yview(f'{mark} linestart')
        except tk.TclError:
            pass

    def _md_slug(self, title):
        """README-style anchor-slug: lowercase, spaces → hyphens, kollaps."""
        import re
        s = title.lower().strip()
        s = re.sub(r'[^\w\s-]', '', s, flags=re.UNICODE)
        s = re.sub(r'\s+', '-', s)
        s = re.sub(r'-+', '-', s)  # kollaps dubbla dashes (t.ex. från em-dash)
        return s

    def _render_markdown(self, txt, md):
        """Enkel markdown → tkinter Text med tags. Stöder headers (# ## ###),
        fetstil (**), inline-kod (`), listor (- och 1.), kodblock (```),
        och länkar [text](url) (visas som klickbar text)."""
        import re
        f = 'TkDefaultFont'
        txt.tag_configure('h1', font=(f, 16, 'bold'),
                          spacing1=8, spacing3=6)
        txt.tag_configure('h2', font=(f, 13, 'bold'),
                          spacing1=14, spacing3=4, foreground='#2c3e50')
        txt.tag_configure('h3', font=(f, 11, 'bold'),
                          spacing1=8, spacing3=2, foreground='#34495e')
        txt.tag_configure('bold', font=(f, 10, 'bold'))
        txt.tag_configure('italic', font=(f, 10, 'italic'))
        txt.tag_configure('code', font=('Courier', 9),
                          background='#f4f4f4')
        txt.tag_configure('codeblock', font=('Courier', 9),
                          background='#f4f4f4', lmargin1=20, lmargin2=20,
                          spacing1=2, spacing3=2)
        txt.tag_configure('bullet', lmargin1=20, lmargin2=40)
        txt.tag_configure('link', foreground='#0645ad', underline=True)
        txt.tag_configure('hr', font=(f, 6), foreground='#ccc',
                          spacing1=4, spacing3=8)

        # Tag för tabellrader — monospace så kolumner alignas
        txt.tag_configure('table', font=('Courier', 9),
                          background='#f8f8f8',
                          lmargin1=12, lmargin2=12)
        txt.tag_configure('table_header', font=('Courier', 9, 'bold'),
                          background='#e8e8e8',
                          lmargin1=12, lmargin2=12)

        # Underpunkter (indragna listrader) och citatrutor ("> ...")
        txt.tag_configure('bullet2', lmargin1=44, lmargin2=64)
        txt.tag_configure('quote', lmargin1=24, lmargin2=24, rmargin=24,
                          foreground='#3a4a5a')
        txt.tag_configure('quote_bullet', lmargin1=36, lmargin2=56,
                          rmargin=24, foreground='#3a4a5a')

        item_re = re.compile(r'^(\s*)(-|\d+\.) +(.*)$')
        image_re = re.compile(r'^!\[([^\]]*)\]\(([^)]+)\)\s*$')
        header_re = re.compile(r'^#{1,3} ')

        def starts_block(l):
            """True om raden inleder något eget (eller är tom) och därför
            inte kan vara en fortsättning på föregående stycke/punkt."""
            st = l.strip()
            if not st or st == '---':
                return True
            if st.startswith(('```', '>', '|')):
                return True
            return bool(header_re.match(l) or item_re.match(l)
                        or image_re.match(l))

        def gather(lines, i, first):
            """Slå ihop first med efterföljande fortsättningsrader till ett
            stycke, som i vanlig markdown. Källfilens radbrytningar inom
            ett stycke försvinner, så texten bryts efter fönstrets bredd.
            Returnerar (text, index för nästa obehandlade rad)."""
            parts = [first.strip()]
            while i < len(lines) and not starts_block(lines[i]):
                parts.append(lines[i].strip())
                i += 1
            return ' '.join(parts), i

        def render(lines, quote=False):
            para_base = ('quote',) if quote else ()
            in_code = False
            i = 0
            while i < len(lines):
                line = lines[i]
                if line.startswith('```'):
                    in_code = not in_code
                    i += 1
                    continue
                if in_code:
                    txt.insert('end', line + '\n', 'codeblock')
                    i += 1
                    continue
                if not line.strip():
                    txt.insert('end', '\n', para_base)
                    i += 1
                    continue
                # Bild som eget block: ![alt](path)
                img_m = image_re.match(line)
                if img_m:
                    self._insert_help_image(txt, img_m.group(1), img_m.group(2))
                    i += 1
                    continue
                # Tabell: rad börjar med '|' och nästa rad är separator (|---|)
                if (line.lstrip().startswith('|') and i + 1 < len(lines)
                        and re.match(r'^\s*\|[\s\-:|]+\|\s*$', lines[i + 1])):
                    # Samla alla efterföljande tabellrader
                    table_lines = []
                    while i < len(lines) and lines[i].lstrip().startswith('|'):
                        table_lines.append(lines[i])
                        i += 1
                    self._render_md_table(txt, table_lines)
                    continue
                # Citatruta: samla raderna, ta bort "> " och rendera innehållet
                if line.lstrip().startswith('>'):
                    inner = []
                    while i < len(lines) and lines[i].lstrip().startswith('>'):
                        inner.append(re.sub(r'^\s*> ?', '', lines[i]))
                        i += 1
                    render(inner, quote=True)
                    continue
                if line.startswith('# '):
                    txt.insert('end', line[2:] + '\n', 'h1')
                elif line.startswith('## '):
                    title = line[3:].strip()
                    mark_name = f'sec_{len(self._help_viewer_marks)}'
                    self._help_viewer_marks[title] = mark_name
                    txt.mark_set(mark_name, 'end-1c')
                    txt.mark_gravity(mark_name, 'left')
                    txt.insert('end', title + '\n', 'h2')
                elif line.startswith('### '):
                    # Underrubriker får länkmål för [text](#slug) men visas
                    # inte i menyn "Gå till avsnitt". Vid samma titel flera
                    # gånger gäller den första.
                    title = line[4:].strip()
                    submarks = self._help_viewer_submarks
                    if title not in submarks:
                        mark_name = f'sub_{len(submarks)}'
                        submarks[title] = mark_name
                        txt.mark_set(mark_name, 'end-1c')
                        txt.mark_gravity(mark_name, 'left')
                    txt.insert('end', line[4:] + '\n', 'h3')
                elif line.strip() == '---':
                    txt.insert('end', '─' * 60 + '\n', 'hr')
                else:
                    m = item_re.match(line)
                    if m:
                        indent, marker, first = m.groups()
                        text, i = gather(lines, i + 1, first)
                        if quote:
                            tag = 'quote_bullet'
                        elif len(indent) >= 2:
                            tag = 'bullet2'
                        else:
                            tag = 'bullet'
                        prefix = '  • ' if marker == '-' else f'  {marker} '
                        self._render_md_inline(
                            txt, text + '\n', base=(tag,), prefix=prefix,
                        )
                    else:
                        text, i = gather(lines, i + 1, line)
                        self._render_md_inline(
                            txt, text + '\n', base=para_base,
                        )
                    continue
                i += 1

        render(md.split('\n'))

    def _render_md_table(self, txt, table_lines):
        """Rendera en GFM-tabell med monospace + kolumn-padding så det
        ser tabell-aktigt ut i tk.Text."""
        import re
        rows = []
        for tline in table_lines:
            t = tline.strip()
            if t.startswith('|'):
                t = t[1:]
            if t.endswith('|'):
                t = t[:-1]
            cells = [c.strip() for c in t.split('|')]
            # Hoppa över separator-rad (bara --- eller :--:)
            if all(re.match(r'^:?-{2,}:?$', c) for c in cells if c):
                continue
            rows.append(cells)
        if not rows:
            return
        ncols = max(len(r) for r in rows)
        widths = [0] * ncols
        for r in rows:
            for i, c in enumerate(r):
                if i < ncols:
                    widths[i] = max(widths[i], len(c))
        for row_idx, r in enumerate(rows):
            parts = []
            for i in range(ncols):
                cell = r[i] if i < len(r) else ''
                parts.append(cell.ljust(widths[i]))
            line = ' │ '.join(parts) + '\n'
            tag = 'table_header' if row_idx == 0 else 'table'
            txt.insert('end', line, tag)

    def _render_md_inline(self, txt, line, base=(), prefix=''):
        """Rendera en rad med inline-formatering (**bold**, `code`,
        [text](url))."""
        import re
        if prefix:
            txt.insert('end', prefix, base)
        pos = 0
        while pos < len(line):
            rest = line[pos:]
            # Fet länk: **[text](url)** — rendera länken, i fetstil
            m = re.match(r'\*\*(\[[^\]]+\]\([^)]+\))\*\*', rest)
            if m:
                self._render_md_inline(
                    txt, m.group(1), base=tuple(base) + ('bold',),
                )
                pos += m.end()
                continue
            m = re.match(r'\*\*([^*]+)\*\*', rest)
            if m:
                txt.insert('end', m.group(1), tuple(base) + ('bold',))
                pos += m.end()
                continue
            m = re.match(r'`([^`]+)`', rest)
            if m:
                txt.insert('end', m.group(1), tuple(base) + ('code',))
                pos += m.end()
                continue
            m = re.match(r'\*([^*\n]+)\*', rest)
            if m and not rest.startswith('**'):
                txt.insert('end', m.group(1), tuple(base) + ('italic',))
                pos += m.end()
                continue
            m = re.match(r'\[([^\]]+)\]\(([^)]+)\)', rest)
            if m:
                link_text = m.group(1)
                target = m.group(2)
                # Unik tag per länk så vi kan bind:a klick till rätt target
                link_tag = f'link_{id(self)}_{len(self._help_link_targets)}'
                start_idx = txt.index('end-1c')
                txt.insert('end', link_text, tuple(base) + ('link', link_tag))
                self._help_link_targets[link_tag] = target
                # Aktivera klick + hover-cursor på taggen
                txt.tag_bind(
                    link_tag, '<Button-1>',
                    lambda e, t=target: self._on_help_link_click(t),
                )
                txt.tag_bind(
                    link_tag, '<Enter>',
                    lambda e, w=txt: w.config(cursor='hand2'),
                )
                txt.tag_bind(
                    link_tag, '<Leave>',
                    lambda e, w=txt: w.config(cursor=''),
                )
                pos += m.end()
                continue
            txt.insert('end', rest[0], tuple(base))
            pos += 1

    def _open_suggest_window(self):
        """Öppna Föreslå plan-fönstret (eller lyft det om redan öppet)."""
        if self._suggest_window is not None:
            try:
                self._suggest_window.top.lift()
                self._suggest_window.top.focus_force()
                return
            except tk.TclError:
                self._suggest_window = None
        # Kräver minst en hämtad plan att utgå ifrån
        has_plan = any(
            t.parsed is not None and t.parsed.plan_name
            for t in self.tabs
        )
        if not has_plan:
            messagebox.showinfo(
                'Planera uttag',
                'Du behöver hämta minst en plan från minpension.se först '
                'som utgångspunkt.\n\n'
                'Använd Verktyg → Hämta från minpension.se... eller '
                'knappen "Hämta plan" till höger.',
                parent=self.root,
            )
            return
        self._suggest_window = SuggestPlanWindow(self)

    def _open_compare_window(self):
        """Öppna jämför-fönstret (eller höj det om redan öppet)."""
        if self._compare_window is not None:
            try:
                self._compare_window.top.lift()
                self._compare_window.top.focus_force()
                return
            except tk.TclError:
                self._compare_window = None
        self._compare_window = CompareWindow(self)

    def _refresh_compare_window(self):
        """Anropas när planer/data ändrats så jämför-fönstret hänger med."""
        if self._compare_window is not None:
            try:
                self._compare_window.refresh_from_data()
            except tk.TclError:
                self._compare_window = None

    def _update_chart_visibility(self, *_):
        """Synka Kvar-linjernas synlighet över alla flikar enligt checkbox-state."""
        states = [v.get() for v in self.show_kvar_vars]
        for tab in self.tabs:
            lines = getattr(tab, '_kvar_lines', None)
            if not lines:
                # Uppdatera ändå min-etiketten även om grafen inte är ritad än
                if hasattr(tab, 'chart_min_frame'):
                    tab._update_chart_min_label()
                continue
            for i, line in enumerate(lines):
                if i < len(states):
                    line.set_visible(states[i])
            # Bygg om legenden så bara synliga linjer listas
            visible = [ln for ln in lines if ln.get_visible()]
            if visible:
                tab.ax.legend(
                    visible, [ln.get_label() for ln in visible],
                    loc=tab._best_legend_loc(),
                )
            else:
                leg = tab.ax.get_legend()
                if leg is not None:
                    leg.remove()
            tab.canvas.draw_idle()
            tab._update_chart_min_label()

    def _update_active_plan_label(self):
        """Uppdatera 'Aktiv plan'-rutan med nuvarande fliks plan-namn + knapp-state."""
        if not hasattr(self, '_active_plan_label'):
            return
        tab = self._current_tab()
        name = ''
        if tab and tab.parsed and tab.parsed.plan_name:
            name = tab.parsed.plan_name
        self._active_plan_label.config(text=name)
        state = 'normal' if len(self.tabs) > 1 else 'disabled'
        self._prev_plan_btn.config(state=state)
        self._next_plan_btn.config(state=state)
        # Hämtningsdatum för aktiv flik (om planen kom från wizarden)
        if hasattr(self, '_fetched_at_label'):
            fetched = tab.fetched_at if tab else None
            self._fetched_at_label.config(
                text=f'Hämtad: {fetched}' if fetched else '',
            )
        # Inkomst per försäkring-knapp — aktiv bara om data är inläst
        if hasattr(self, '_insurance_data_btn'):
            has_data = False
            if tab and tab.parsed and tab.parsed.insurances:
                has_data = any(
                    ins.amounts_before_tax for ins in tab.parsed.insurances
                )
            self._insurance_data_btn.config(
                state='normal' if has_data else 'disabled',
            )

    def _prev_plan(self):
        if len(self.tabs) <= 1:
            return
        idx = self._current_tab_index()
        new_idx = (idx - 1) % len(self.tabs)
        self.notebook.select(self.tabs[new_idx].frame)

    def _next_plan(self):
        if len(self.tabs) <= 1:
            return
        idx = self._current_tab_index()
        new_idx = (idx + 1) % len(self.tabs)
        self.notebook.select(self.tabs[new_idx].frame)

    def _close_current_tab(self):
        tab = self._current_tab()
        if tab is not None:
            self.close_tab(tab)

    def _new_document(self):
        """Skapa ett nytt tomt dokument. Frågar om osparade ändringar först."""
        if self._settings_dirty or self._plans_dirty:
            if not self._confirm_unsaved_before_load(
                discard_label='Stäng utan att spara'
            ):
                return
        self.root.config(cursor='watch')
        try:
            self._clear_all_tabs()
            self.root.update_idletasks()
            self.add_tab()
            self._current_file = None
            self._compare_state = {}
            self._expense_categories = None
            self._update_set1_lock_state()
            if self._expense_window is not None:
                try:
                    self._expense_window.reload_from_app()
                except tk.TclError:
                    self._expense_window = None
            self._settings_dirty = False
            self._plans_dirty = False
            self._update_window_title()
            self.root.after_idle(self._post_load_cleanup)
        finally:
            self.root.config(cursor='')

    def _close_document(self):
        """Stäng aktuellt dokument — funktionellt samma som Nytt dokument."""
        self._new_document()

    def _build_layout(self):
        # Topprad: globala inställningar
        top = ttk.Frame(self.root, padding=(8, 8, 8, 4))
        top.pack(fill='x')
        self._build_global_controls(top)

        # Style: aktiv plan-flik får fet text så den står ut tydligare
        style = ttk.Style()
        style.configure('TNotebook.Tab', font=('TkDefaultFont', 9))
        style.map('TNotebook.Tab', font=[('selected', ('TkDefaultFont', 9, 'bold'))])

        # Resten: fliknotebook
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill='both', expand=True)
        self.notebook.bind('<Button-3>', self._on_notebook_right_click)
        self.notebook.bind('<<NotebookTabChanged>>', self._on_tab_changed)
        # Hover-tooltip på flik med hämtningsdatum
        self._tab_tooltip_win = None
        self._tab_tooltip_index = None
        self.notebook.bind('<Motion>', self._on_notebook_hover, add='+')
        self.notebook.bind('<Leave>', self._hide_tab_tooltip, add='+')
        # Drag-och-släpp för att ordna om flikar
        self._drag_tab_index = None
        self.notebook.bind('<ButtonPress-1>', self._on_tab_press)
        self.notebook.bind('<B1-Motion>', self._on_tab_drag)
        self.notebook.bind('<ButtonRelease-1>', self._on_tab_release)

        # Visas i stället för flikarna när ingen plan är inläst (den tomma
        # fliken finns kvar internt men syns inte)
        self._no_plan_frame = ttk.Frame(self.root)
        ttk.Label(
            self._no_plan_frame,
            text=NO_PLAN_TEXT, justify='center',
            font=('TkDefaultFont', 11), foreground='#555',
        ).place(relx=0.5, rely=0.4, anchor='center')
        self._no_plan_shown = False

        # Inga input-event-bindningar behövs längre för debounce-timer — chunked recalc
        # bygger in responsiveness via after() mellan flikarna.

    def _update_no_plan_view(self):
        """Visa flikarna om minst en plan är inläst, annars en förklarande
        text i samma yta."""
        frame = getattr(self, '_no_plan_frame', None)
        if frame is None:
            return
        show_text = not any(t.parsed is not None for t in self.tabs)
        if show_text == self._no_plan_shown:
            return
        self._no_plan_shown = show_text
        try:
            if show_text:
                self.notebook.pack_forget()
                frame.pack(fill='both', expand=True)
            else:
                frame.pack_forget()
                self.notebook.pack(fill='both', expand=True)
        except tk.TclError:
            pass

    def _build_global_controls(self, parent):
        # Kolumnbeskrivning längst till vänster
        desc_frame = ttk.LabelFrame(parent, text="Kolumnbeskrivning", padding=8)
        desc_frame.pack(side='left', anchor='n', padx=(0, 12), fill='y')
        for i, (term, desc) in enumerate(COLUMN_DESCRIPTIONS):
            ttk.Label(
                desc_frame, text=term,
                font=('TkDefaultFont', 9, 'bold'),
            ).grid(row=i, column=0, sticky='w', padx=(0, 8))
            ttk.Label(
                desc_frame, text=desc,
                font=('TkDefaultFont', 9),
            ).grid(row=i, column=1, sticky='w')

        # Sparande i egen grupp
        sp_frame = ttk.LabelFrame(parent, text="Sparande", padding=8)
        sp_frame.pack(side='left', anchor='n', padx=(0, 12), fill='y')
        sp_row = ttk.Frame(sp_frame)
        sp_row.pack(pady=4)
        sp_entry = ttk.Entry(
            sp_row, textvariable=self.sparande_var, width=15,
            validate='key', validatecommand=self._digits_only_vcmd,
        )
        sp_entry.pack(side='left')
        ttk.Label(sp_row, text="kr").pack(side='left', padx=(4, 0))
        self._bind_entry_recalc(sp_entry)

        # Tillväxt: checkbox + procent-input (compounderas månadsvis)
        growth_row = ttk.Frame(sp_frame)
        growth_row.pack(pady=(2, 0), fill='x')
        growth_cb = ttk.Checkbutton(
            growth_row, text="Tillväxt",
            variable=self.growth_enabled_var,
            command=self._on_global_change,
        )
        growth_cb.pack(side='left')
        pct_entry = ttk.Entry(
            growth_row, textvariable=self.growth_pct_var, width=5,
            validate='key', validatecommand=self._percent_vcmd,
        )
        pct_entry.pack(side='left', padx=(4, 0))
        ttk.Label(growth_row, text="%/år").pack(side='left', padx=(2, 0))
        self._bind_entry_recalc(pct_entry)

        # Räkna till ålder: sista året i simuleringen = året man fyller detta
        end_age_row = ttk.Frame(sp_frame)
        end_age_row.pack(pady=(6, 0), fill='x')
        ttk.Label(end_age_row, text="Räkna till ålder:").pack(side='left')
        end_age_sb = ttk.Spinbox(
            end_age_row, textvariable=self.end_age_var, width=4,
            from_=MIN_END_AGE, to=MAX_END_AGE, increment=1,
            validate='key', validatecommand=self._digits_only_vcmd,
            command=self._on_global_change,
        )
        end_age_sb.pack(side='left', padx=(4, 0))
        ttk.Label(end_age_row, text="år").pack(side='left', padx=(2, 0))
        self._bind_entry_recalc(end_age_sb)
        _Tooltip(
            end_age_sb,
            lambda: (
                f"Simuleringen räknar till och med året du fyller denna "
                f"ålder ({MIN_END_AGE}–{MAX_END_AGE}, normalt {DEFAULT_END_AGE})."
            ),
        )

        # Simuleringsmodell: hur diff tillämpas relativt räntan.
        # Synlig endast om Expert → "Tillämpning av tillväxt" är ikryssad.
        self._growth_mode_row = ttk.Frame(sp_frame)
        ttk.Label(self._growth_mode_row, text="Tillämpning:").pack(side='left')
        mode_combo = ttk.Combobox(
            self._growth_mode_row, textvariable=self.growth_mode_var,
            values=['Månadsvis', 'Årsvis'],
            state='readonly', width=10,
        )
        mode_combo.pack(side='left', padx=(4, 0))
        mode_combo.bind('<<ComboboxSelected>>', lambda e: self._on_global_change())
        # Visa rad nu om expert-läget är på
        if self.expert_growth_mode_visible_var.get():
            self._growth_mode_row.pack(pady=(2, 0), fill='x')

        # Kostnadsbrytpunkter i egen grupp
        br_frame = ttk.LabelFrame(parent, text="Utgiftsbrytpunkter (välj aktivt set)", padding=8)
        br_frame.pack(side='left', anchor='n')

        # Contextmeny för kostnadsfält — justera värdet med fasta delta
        self._cost_context_target = None
        self._cost_context_menu = tk.Menu(self.root, tearoff=False)
        for delta in (-2000, -1500, -1000, -500, -250, 250, 500, 1000, 1500, 2000):
            label = f"{delta:+,d}".replace(',', '\xa0')
            self._cost_context_menu.add_command(
                label=label,
                command=lambda d=delta: self._apply_cost_delta(d),
            )

        ttk.Label(br_frame, text="T.o.m.\nålder", justify='center').grid(row=0, column=0, padx=2)
        self._radio_buttons = []
        for s in range(NUM_COST_SETS):
            cell = ttk.Frame(br_frame)
            cell.grid(row=0, column=1 + s, padx=1)
            rb = ttk.Radiobutton(
                cell, text=f"Set {s+1}",
                variable=self.active_set_var, value=s,
            )
            rb.pack(side='left')
            rb.bind('<Left>', lambda e: self._set_nav(-1))
            rb.bind('<Right>', lambda e: self._set_nav(1))
            rb.bind('<Up>', lambda e: 'break')    # konsumera Up (radio är översta raden)
            rb.bind('<Down>', lambda e, s=s: self._radio_down(s))
            # Härled-knapp för Set 2–5 (Set 1 är källa och behöver ingen)
            if s > 0:
                btn = ttk.Button(
                    cell, text='▾', width=2,
                    command=lambda ts=s: self._open_derive_dialog(ts),
                )
                btn.pack(side='left', padx=(2, 0))
            self._radio_buttons.append(rb)

        for i in range(len(DEFAULT_BRACKETS)):
            row_entries = []
            age_entry = ttk.Entry(
                br_frame, textvariable=self.age_vars[i], width=5,
                validate='key', validatecommand=self._digits_only_vcmd,
            )
            age_entry.grid(row=i + 1, column=0, padx=2, pady=1)
            # Tooltip som visar åldersintervallet för raden
            _Tooltip(age_entry, lambda i=i: self._age_range_text(i))
            row_entries.append(age_entry)
            for s in range(NUM_COST_SETS):
                cost_entry = ttk.Entry(
                    br_frame, textvariable=self.cost_sets[s][i], width=7,
                    validate='key', validatecommand=self._digits_only_vcmd,
                )
                cost_entry.grid(row=i + 1, column=1 + s, padx=1, pady=1)
                cost_entry.bind('<Button-3>', self._show_cost_context)
                row_entries.append(cost_entry)
            self.bracket_entries.append(row_entries)

        # Pilnavigering + recalc-bindning som bara triggar vid faktisk värdeändring
        for r, row in enumerate(self.bracket_entries):
            for c, entry in enumerate(row):
                entry.bind('<Left>', lambda e, r=r, c=c: self._nav_left(e, r, c))
                entry.bind('<Right>', lambda e, r=r, c=c: self._nav_right(e, r, c))
                entry.bind('<Up>', lambda e, r=r, c=c: self._nav_up(e, r, c))
                entry.bind('<Down>', lambda e, r=r, c=c: self._nav_down(e, r, c))
                self._bind_entry_recalc(entry)

        # Diff-etikett under varje Set 2-5-kolumn: visar hur setten förhåller
        # sig till Set 1 (t.ex. "+500/rad", "×110 %" eller "Manuell")
        self._set_diff_labels = [None] * NUM_COST_SETS
        for s in range(1, NUM_COST_SETS):
            lbl = ttk.Label(
                br_frame, text='', font=('TkDefaultFont', 8),
                foreground='#666', anchor='center', justify='center',
            )
            lbl.grid(
                row=len(DEFAULT_BRACKETS) + 1, column=1 + s,
                padx=1, pady=(2, 0), sticky='ew',
            )
            self._set_diff_labels[s] = lbl

        # Genväg till Utgifts-detaljer (Vy-menyns motsvarighet)
        details_row = ttk.Frame(br_frame)
        details_row.grid(
            row=len(DEFAULT_BRACKETS) + 2, column=0,
            columnspan=1 + NUM_COST_SETS, sticky='w', pady=(6, 0),
        )
        ttk.Button(
            details_row, text='Utgifts-detaljer...',
            command=self._open_expense_window,
        ).pack(side='left')

        # Visa/dölj Kvar-grafer
        viz_frame = ttk.LabelFrame(parent, text="Visa i diagram", padding=8)
        viz_frame.pack(side='left', anchor='n', padx=(12, 0), fill='y')
        for i in range(3):
            cb = ttk.Checkbutton(
                viz_frame, text=KVAR_LABELS[i],
                variable=self.show_kvar_vars[i],
                command=self._update_chart_visibility,
            )
            cb.pack(anchor='w', pady=1)

        # Aktiv plan-info med navigeringspilar (visas till höger om kostnadsbrytpunkter)
        plan_info_frame = ttk.LabelFrame(parent, text="Aktiv plan", padding=8)
        plan_info_frame.pack(side='left', anchor='n', padx=(12, 0), fill='y')
        nav_row = ttk.Frame(plan_info_frame)
        nav_row.pack(pady=4, padx=4)
        self._prev_plan_btn = ttk.Button(
            nav_row, text='◀', width=3, command=self._prev_plan,
        )
        self._prev_plan_btn.pack(side='left')
        self._active_plan_label = ttk.Label(
            nav_row, text='',
            font=('TkDefaultFont', 12, 'bold'),
        )
        self._active_plan_label.pack(side='left', padx=8)
        self._next_plan_btn = ttk.Button(
            nav_row, text='▶', width=3, command=self._next_plan,
        )
        self._next_plan_btn.pack(side='left')
        # "Hämtad: YYYY-MM-DD HH:MM" direkt under plan-namnet (tom om manuellt)
        self._fetched_at_label = ttk.Label(
            plan_info_frame, text='',
            font=('TkDefaultFont', 9), foreground='#666',
        )
        self._fetched_at_label.pack(anchor='w', padx=4, pady=(2, 0))
        self._insurance_data_btn = ttk.Button(
            plan_info_frame, text='Inkomst per försäkring...',
            command=self._open_income_window,
        )
        self._insurance_data_btn.pack(anchor='w', padx=4, pady=(4, 0))
        ttk.Button(
            plan_info_frame, text='Månadsvis detalj...',
            command=self._open_monthly_window,
        ).pack(anchor='w', padx=4, pady=(2, 0))
        ttk.Button(
            plan_info_frame, text='Jämför planer...',
            command=self._open_compare_window,
        ).pack(anchor='w', padx=4, pady=(2, 0))

        # Genvägsknapp till minpension.se-wizarden
        minp_frame = ttk.LabelFrame(parent, text="minpension.se", padding=8)
        minp_frame.pack(side='left', anchor='n', padx=(12, 0), fill='y')
        ttk.Button(
            minp_frame, text='Hämta plan',
            command=self._open_minpension_wizard,
        ).pack(pady=4, padx=4)
        ttk.Button(
            minp_frame, text='Planera uttag',
            command=self._open_suggest_window,
        ).pack(pady=(0, 4), padx=4)

    def _setup_traces(self):
        # Radio-knappen byter set i ett klick → recalc direkt
        self.active_set_var.trace_add('write', self._on_global_change)
        # Textfält: trace markerar bara dirty per tangenttryck — recalc triggas via FocusOut
        self.sparande_var.trace_add('write', self._on_var_dirty)
        self.growth_enabled_var.trace_add('write', self._on_var_dirty)
        self.growth_pct_var.trace_add('write', self._on_var_dirty)
        self.growth_mode_var.trace_add('write', self._on_var_dirty)
        self.end_age_var.trace_add('write', self._on_var_dirty)
        for age_var in self.age_vars:
            age_var.trace_add('write', self._on_var_dirty)
        for cost_set in self.cost_sets:
            for cost_var in cost_set:
                cost_var.trace_add('write', self._on_var_dirty)

    def _on_var_dirty(self, *_):
        """Trace-handler för textfält — bara dirty, ingen recalc."""
        self._mark_settings_dirty()

    # ---- Recalc-binding för Entry: bara vid faktisk värdeändring ----

    def _bind_entry_recalc(self, entry):
        """Lägg till FocusIn/FocusOut/Return så recalc bara körs om värdet ändrats."""
        entry.bind('<FocusIn>', self._on_entry_focus_in)
        entry.bind('<FocusOut>', self._on_entry_focus_out)
        entry.bind('<Return>', self._on_entry_return)

    def _on_entry_focus_in(self, event):
        event.widget._initial_value = event.widget.get()

    def _on_entry_focus_out(self, event):
        initial = getattr(event.widget, '_initial_value', None)
        if initial is not None and initial != event.widget.get():
            self._on_global_change(event)
            event.widget._initial_value = event.widget.get()

    def _on_entry_return(self, event):
        self._on_entry_focus_out(event)

    def _on_global_change(self, *_):
        # Visa det värde som faktiskt används om fältet är tomt/utanför intervallet
        if self.end_age_var.get().strip() != str(self.get_end_age()):
            self.end_age_var.set(str(self.get_end_age()))
        self._mark_settings_dirty()
        # Kolla om användaren har manuellt redigerat något Set med lagrad regel
        # → rensa den regeln (så vi inte skriver över manuell ändring senare)
        self._invalidate_stale_derive_rules()
        self._update_set_diff_labels()
        self._start_recalc()

    def _start_recalc(self):
        """Schemalägg chunked recalc med ny gen (avbryter eventuell pågående)."""
        if not any(tab.parsed for tab in self.tabs):
            return
        self._recalc_gen += 1
        my_gen = self._recalc_gen
        self.root.config(cursor='watch')
        self.root.after(0, lambda: self._recalc_step(my_gen, 0))

    def _recalc_step(self, gen: int, idx: int):
        """Beräkna en flik åt gången. Avbryter om en nyare gen påbörjats."""
        if gen != self._recalc_gen:
            return  # avbruten av en senare ändring
        if idx >= len(self.tabs):
            self.root.config(cursor='')
            self._refresh_compare_window()
            # Uppdatera Planera manuellt-grafen så utgifts-set-ändringar syns
            if self._suggest_window is not None:
                try:
                    self._suggest_window._schedule_manual_recalc()
                except tk.TclError:
                    self._suggest_window = None
            # Uppdatera Inkomst per försäkring-fönstret så inkomst/utgifter-
            # grafen speglar det nya utgifts-setet
            if self._insurance_income_window is not None:
                try:
                    win = self._insurance_income_window
                    win.refresh_for_tab(win.tab)
                except tk.TclError:
                    self._insurance_income_window = None
            return
        tab = self.tabs[idx]
        if tab.parsed:
            tab.recalculate()
        # Yielda till event-loopen så input/klick processas mellan flikarna
        self.root.after(1, lambda: self._recalc_step(gen, idx + 1))

    # ---- Pilnavigering mellan bracket-fält ----

    def _focus_entry(self, entry, at_end=True):
        entry.focus_set()
        entry.icursor('end' if at_end else 0)

    def _set_nav(self, delta):
        """Byt aktivt set via Left/Right på radioknappen."""
        current = self.active_set_var.get()
        new = max(0, min(NUM_COST_SETS - 1, current + delta))
        if new != current:
            self.active_set_var.set(new)
            self._radio_buttons[new].focus_set()
        return 'break'

    def _age_range_text(self, row_idx: int) -> str:
        """Beskrivning av åldersintervallet för en brytpunkt-rad."""
        try:
            current = int(self.age_vars[row_idx].get())
        except ValueError:
            return ''
        if row_idx == 0:
            return f"Utgifter gäller t.o.m {current} år"
        try:
            prev = int(self.age_vars[row_idx - 1].get())
        except ValueError:
            return f"Utgifter gäller upp till {current} år"
        return f"Utgifter gäller {prev + 1} – {current} år"

    def _radio_down(self, set_index):
        """Down på radioknapp → fokusera översta kostnadscellen i samma kolumn."""
        col = set_index + 1  # kolumn 0 är ålder, kolumn 1+ är kostnadsset
        if self.bracket_entries and col < len(self.bracket_entries[0]):
            self._focus_entry(self.bracket_entries[0][col], at_end=True)
        return 'break'

    def _show_cost_context(self, event):
        self._cost_context_target = event.widget
        try:
            self._cost_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._cost_context_menu.grab_release()

    def _apply_cost_delta(self, delta: int):
        entry = self._cost_context_target
        if entry is None:
            return
        try:
            current = int(entry.get())
        except ValueError:
            current = 0
        new_value = max(0, current + delta)
        entry.delete(0, 'end')
        entry.insert(0, str(new_value))
        self._on_global_change()

    def _apply_derive_rules(self):
        """Tillämpa lagrade härledningsregler för Set 2-5 baserat på Set 1.
        Set med regel None hoppas över (manuellt inmatade). Suppress dirty
        under skrivningen — den anropande koden ansvarar för recalc."""
        n = len(self.age_vars)
        try:
            base = [int(self.cost_sets[0][j].get() or '0') for j in range(n)]
        except (ValueError, AttributeError):
            return
        prev = self._suppress_dirty
        self._suppress_dirty = True
        try:
            for s in range(1, NUM_COST_SETS):
                rule = self._derive_rules[s]
                if not rule:
                    continue
                mode = rule.get('mode')
                val = rule.get('value')
                if val is None:
                    continue
                for j in range(n):
                    if mode == 'kr':
                        nv = int(round(base[j] + val))
                    elif mode == 'pct':
                        nv = int(round(base[j] * val))
                    else:
                        continue
                    self.cost_sets[s][j].set(str(max(0, nv)))
        finally:
            self._suppress_dirty = prev

    def _invalidate_stale_derive_rules(self):
        """Rensa reglar för Set 2-5 där nuvarande värden inte längre matchar
        (dvs användaren har manuellt redigerat setet). Anropas efter user-
        triggade global-change-events."""
        n = len(self.age_vars)
        try:
            base = [int(self.cost_sets[0][j].get() or '0') for j in range(n)]
        except (ValueError, AttributeError):
            return
        for s in range(1, NUM_COST_SETS):
            rule = self._derive_rules[s]
            if not rule:
                continue
            mode = rule.get('mode')
            val = rule.get('value')
            if val is None:
                self._derive_rules[s] = None
                continue
            try:
                actual = [int(self.cost_sets[s][j].get() or '0') for j in range(n)]
            except (ValueError, AttributeError):
                continue
            matches = True
            for j in range(n):
                if mode == 'kr':
                    expected = max(0, int(round(base[j] + val)))
                elif mode == 'pct':
                    expected = max(0, int(round(base[j] * val)))
                else:
                    matches = False
                    break
                if actual[j] != expected:
                    matches = False
                    break
            if not matches:
                self._derive_rules[s] = None

    def _update_set_diff_labels(self):
        """Visa hur Set 2-5 förhåller sig till Set 1 (delta i kr, procent
        eller 'Manuell'). Kallas när kostnadsvärden ändras."""
        if not hasattr(self, '_set_diff_labels'):
            return
        try:
            base = [int(v.get() or '0') for v in self.cost_sets[0]]
        except (ValueError, AttributeError):
            return
        n = len(base)
        for s in range(1, NUM_COST_SETS):
            lbl = self._set_diff_labels[s]
            if lbl is None:
                continue
            try:
                vals = [int(v.get() or '0') for v in self.cost_sets[s]]
            except (ValueError, AttributeError):
                lbl.config(text='')
                continue

            # Suffix ⟳ när lagrad regel finns → auto-uppdateras vid Set 1-ändring
            has_rule = self._derive_rules[s] is not None
            suffix = '  ⟳' if has_rule else ''

            # Testa: konstant delta per rad?
            deltas = [vals[i] - base[i] for i in range(n)]
            if all(d == deltas[0] for d in deltas):
                d = deltas[0]
                if d == 0:
                    text = '= Set 1'
                else:
                    sign = '+' if d > 0 else '−'
                    text = f'Set 1 {sign} {abs(d):,}'.replace(',', '\xa0')
                lbl.config(text=text + suffix, foreground='#556677')
                continue

            # Testa: konstant procent-faktor?
            if all(b > 0 for b in base):
                factors = [vals[i] / base[i] for i in range(n)]
                first = factors[0]
                if all(abs(f - first) < 0.005 for f in factors):
                    pct = round(first * 100)
                    text = f'Set 1 × {pct} %'
                    lbl.config(text=text + suffix, foreground='#556677')
                    continue

            lbl.config(text='Manuell', foreground='#888888')

    def _open_derive_dialog(self, target_set_idx: int):
        """Öppna dialog för att härleda Set (target_set_idx+1) från Set 1."""
        dialog = tk.Toplevel(self.root)
        dialog.title(f"Härled Set {target_set_idx + 1} från Set 1")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()

        main = ttk.Frame(dialog, padding=16)
        main.pack()

        ttk.Label(
            main,
            text=f"Beräkna alla värden i Set {target_set_idx + 1} från Set 1:",
            font=('TkDefaultFont', 9, 'bold'),
        ).grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 8))

        # Förfyll med tidigare sparad regel om sådan finns för detta set
        existing = self._derive_rules[target_set_idx]
        default_mode = 'kr'
        default_val = '0'
        if existing:
            if existing.get('mode') == 'kr':
                default_mode = 'kr'
                default_val = f"{existing.get('value', 0):g}"
            elif existing.get('mode') == 'pct':
                default_mode = 'pct'
                pct = (existing.get('value', 1.0) - 1.0) * 100.0
                default_val = f'{pct:g}'
        mode_var = tk.StringVar(value=default_mode)
        value_var = tk.StringVar(value=default_val)

        ttk.Radiobutton(
            main, text='Lägg till/dra av kronor per rad (negativt = minska)',
            variable=mode_var, value='kr',
        ).grid(row=1, column=0, columnspan=2, sticky='w')
        ttk.Radiobutton(
            main, text='Procent-förändring (t.ex. -10 = 10 % lägre, 25 = 25 % högre)',
            variable=mode_var, value='pct',
        ).grid(row=2, column=0, columnspan=2, sticky='w', pady=(0, 8))

        entry_row = ttk.Frame(main)
        entry_row.grid(row=3, column=0, columnspan=2, sticky='w', pady=(0, 12))
        ttk.Label(entry_row, text='Värde:').pack(side='left')
        entry = ttk.Entry(entry_row, textvariable=value_var, width=10)
        entry.pack(side='left', padx=(6, 0))
        entry.focus_set()
        entry.select_range(0, 'end')

        # Kaskad-alternativ: fyll också Set (X+1)..Set 5 med en inkrementell
        # ökning från föregående set. Visas bara när det finns senare set att
        # fylla (dvs för Set 2-4, ej för Set 5).
        # Förfyll kaskad-fält om alla efterföljande set har regler som matchar
        # en konstant inkrementell ökning från detta set.
        cascade_default = False
        inc_default = '0'
        if existing and target_set_idx < NUM_COST_SETS - 1:
            later = self._derive_rules[target_set_idx + 1:NUM_COST_SETS]
            if all(r is not None and r.get('mode') == existing.get('mode') for r in later):
                if existing.get('mode') == 'kr':
                    prev_val = existing.get('value', 0)
                    inc_vals = []
                    for r in later:
                        inc_vals.append(r.get('value', 0) - prev_val)
                        prev_val = r.get('value', 0)
                    if inc_vals and all(abs(iv - inc_vals[0]) < 0.001 for iv in inc_vals):
                        cascade_default = True
                        inc_default = f'{inc_vals[0]:g}'
                elif existing.get('mode') == 'pct':
                    prev_val = existing.get('value', 1.0)
                    inc_pcts = []
                    for r in later:
                        cur = r.get('value', 1.0)
                        if prev_val > 0:
                            inc_pcts.append((cur / prev_val - 1.0) * 100.0)
                        prev_val = cur
                    if inc_pcts and all(abs(p - inc_pcts[0]) < 0.01 for p in inc_pcts):
                        cascade_default = True
                        inc_default = f'{inc_pcts[0]:g}'
        cascade_var = tk.BooleanVar(value=cascade_default)
        inc_var = tk.StringVar(value=inc_default)
        cascade_frame = ttk.Frame(main)
        cascade_entry_row = ttk.Frame(cascade_frame)
        has_later_sets = target_set_idx < NUM_COST_SETS - 1
        if has_later_sets:
            later_names = ', '.join(
                f'Set {i + 1}' for i in range(target_set_idx + 1, NUM_COST_SETS)
            )
            cb = ttk.Checkbutton(
                cascade_frame,
                text=f'Fyll även efterföljande set ({later_names}) '
                     'med inkrementell ökning från föregående set',
                variable=cascade_var,
            )
            cb.pack(anchor='w')
            ttk.Label(
                cascade_entry_row, text='Inkrementell ökning per set:',
            ).pack(side='left')
            inc_entry = ttk.Entry(cascade_entry_row, textvariable=inc_var, width=10)
            inc_entry.pack(side='left', padx=(6, 0))
            ttk.Label(
                cascade_entry_row, text='(samma enhet som ovan)',
                foreground='#666',
            ).pack(side='left', padx=(6, 0))
            cascade_entry_row.pack(anchor='w', padx=(22, 0), pady=(2, 0))
            cascade_frame.grid(
                row=4, column=0, columnspan=2, sticky='w', pady=(0, 12),
            )

            def _toggle_inc(*_):
                state = 'normal' if cascade_var.get() else 'disabled'
                inc_entry.configure(state=state)
            cascade_var.trace_add('write', _toggle_inc)
            _toggle_inc()

        def _apply_op(src_vals, val, mode):
            out = []
            for src in src_vals:
                if mode == 'kr':
                    nv = int(round(src + val))
                else:
                    nv = int(round(src * (1.0 + val / 100.0)))
                out.append(max(0, nv))
            return out

        def apply():
            raw = value_var.get().strip().replace(',', '.')
            try:
                val = float(raw)
            except ValueError:
                messagebox.showerror(
                    "Ogiltigt värde", "Ange ett tal.", parent=dialog,
                )
                return
            mode = mode_var.get()

            n = len(self.age_vars)
            src_vals = []
            for i in range(n):
                s = self.cost_sets[0][i].get().strip()
                try:
                    src_vals.append(int(s) if s else 0)
                except ValueError:
                    src_vals.append(0)

            # Först: Set X från Set 1
            new_vals = _apply_op(src_vals, val, mode)
            for i, nv in enumerate(new_vals):
                self.cost_sets[target_set_idx][i].set(str(nv))
            # Lagra regel: Set X = Set 1 (+ val kr) eller × faktor
            if mode == 'kr':
                self._derive_rules[target_set_idx] = {'mode': 'kr', 'value': val}
            else:
                self._derive_rules[target_set_idx] = {
                    'mode': 'pct', 'value': 1.0 + val / 100.0,
                }

            # Kaskad: Set (X+1)..Set 5 från föregående set med inkrement
            if has_later_sets and cascade_var.get():
                raw_inc = inc_var.get().strip().replace(',', '.')
                try:
                    inc = float(raw_inc)
                except ValueError:
                    messagebox.showerror(
                        "Ogiltig inkrementell ökning",
                        "Ange ett tal för inkrementell ökning.", parent=dialog,
                    )
                    return
                prev_vals = new_vals
                for s in range(target_set_idx + 1, NUM_COST_SETS):
                    prev_vals = _apply_op(prev_vals, inc, mode)
                    for i, nv in enumerate(prev_vals):
                        self.cost_sets[s][i].set(str(nv))
                    # Lagra regel för cascade-setet — kumulativt från Set 1
                    prev_rule = self._derive_rules[s - 1]
                    if mode == 'kr' and prev_rule and prev_rule.get('mode') == 'kr':
                        self._derive_rules[s] = {
                            'mode': 'kr',
                            'value': prev_rule['value'] + inc,
                        }
                    elif mode == 'pct' and prev_rule and prev_rule.get('mode') == 'pct':
                        self._derive_rules[s] = {
                            'mode': 'pct',
                            'value': prev_rule['value'] * (1.0 + inc / 100.0),
                        }

            dialog.destroy()
            self._on_global_change()

        btn_row = ttk.Frame(main)
        btn_row.grid(row=5, column=0, columnspan=2, sticky='e')
        ttk.Button(btn_row, text='Avbryt', command=dialog.destroy).pack(
            side='right', padx=(6, 0),
        )
        ttk.Button(btn_row, text='Verkställ', command=apply).pack(side='right')

        dialog.bind('<Return>', lambda e: apply())
        dialog.bind('<Escape>', lambda e: dialog.destroy())

        center_dialog_on_parent(dialog, self.root)

    def _nav_left(self, event, row, col):
        if event.widget.index('insert') == 0 and col > 0:
            self._focus_entry(self.bracket_entries[row][col - 1], at_end=True)
            return 'break'

    def _nav_right(self, event, row, col):
        entry = event.widget
        if entry.index('insert') >= len(entry.get()) and col < len(self.bracket_entries[row]) - 1:
            self._focus_entry(self.bracket_entries[row][col + 1], at_end=False)
            return 'break'

    def _nav_up(self, event, row, col):
        if row > 0:
            self._focus_entry(self.bracket_entries[row - 1][col], at_end=True)
            return 'break'
        # Översta raden + kostnadskolumn (col >= 1) → flytta upp till radioknappen
        # och aktivera samtidigt motsvarande set
        if col >= 1 and (col - 1) < len(self._radio_buttons):
            new_set = col - 1
            self.active_set_var.set(new_set)
            self._radio_buttons[new_set].focus_set()
            return 'break'

    def _nav_down(self, event, row, col):
        if row < len(self.bracket_entries) - 1:
            self._focus_entry(self.bracket_entries[row + 1][col], at_end=True)
            return 'break'

    # ---- Globala värden ----

    def get_sparande(self):
        try:
            return float(self.sparande_var.get().replace(' ', '').replace('\xa0', ''))
        except ValueError:
            return None

    def get_end_age(self) -> int:
        """Ålder som simuleringen räknar till. Ogiltigt/tomt fält ger
        standardvärdet; värdet hålls inom MIN_END_AGE–MAX_END_AGE."""
        try:
            v = int(self.end_age_var.get().strip())
        except (ValueError, tk.TclError):
            return DEFAULT_END_AGE
        return max(MIN_END_AGE, min(MAX_END_AGE, v))

    def _sync_end_age(self, *_):
        """Håll modul-värdet calc.END_AGE (som calculate_plan m.fl. läser) i synk
        med fältet."""
        calc.END_AGE = self.get_end_age()

    def get_growth_pct(self):
        """Returnerar årlig tillväxt i procent, 0.0 om checkboxen är av eller fältet ogiltigt."""
        if not self.growth_enabled_var.get():
            return 0.0
        try:
            s = self.growth_pct_var.get().replace(',', '.').replace(' ', '').strip()
            if not s:
                return 0.0
            return max(0.0, float(s))
        except ValueError:
            return 0.0

    def get_growth_mode(self) -> str:
        """Returnerar 'monthly' eller 'yearly'.

        När Expert-läget för tillämpning är av tvingas 'monthly'. När det är på
        respekteras dropdownens värde ('Månadsvis' → 'monthly', annars 'yearly').
        """
        if not self.expert_growth_mode_visible_var.get():
            return 'monthly'
        return 'monthly' if self.growth_mode_var.get() == 'Månadsvis' else 'yearly'

    def get_brackets(self):
        active = self.active_set_var.get()
        brackets = []
        for age_var, cost_var in zip(self.age_vars, self.cost_sets[active]):
            try:
                age = int(age_var.get())
                c = int(cost_var.get())
                brackets.append((age, c))
            except ValueError:
                return None
        brackets.sort(key=lambda x: x[0])
        return brackets

    # ---- Planhantering ----

    def add_tab(self, select: bool = True):
        """Skapar och lägger till en ny flik. select=False används under load
        för att undvika att varje ny flik blir momentant aktiv (vilket annars
        triggar onödig matplotlib-rendering)."""
        tab = PlanTab(self, self.notebook)
        self.tabs.append(tab)
        if select:
            self.notebook.select(tab.frame)
        self._mark_plans_dirty()
        self._update_no_plan_view()
        return tab

    def close_tab(self, tab):
        """Stäng en plan. Om det är sista planen: rensa innehållet istället.
        Data läggs på _closed_tabs-stacken så användaren kan ångra."""
        # Push undo-data innan vi förlorar tab-referensen (bara om tab har
        # nåt att komma ihåg — parsed eller paste_text)
        has_data = (
            (tab.parsed is not None and tab.parsed.plan_name)
            or bool(tab.paste_text.get('1.0', 'end-1c').strip())
        )
        if has_data:
            self._closed_tabs.append(self._build_plan_save_entry(tab))
            self._update_undo_close_menu_state()

        if len(self.tabs) <= 1:
            tab._placeholder_visible = False  # delete tar bort placeholder också
            tab.paste_text.delete('1.0', 'end')
            tab._clear_outputs()
            tab._show_paste_placeholder()
        else:
            self.notebook.forget(tab.frame)
            self.tabs.remove(tab)
        self._mark_plans_dirty()
        self._update_no_plan_view()
        # Sync Jämför-fönstret så borttagen plan försvinner från listan
        self._refresh_compare_window()
        # Sync Föreslå plan-fönstret så nya/borttagna planer syns i dropdown
        if self._suggest_window is not None:
            try:
                self._suggest_window._refresh_suggest_bases()
                self._suggest_window._rebuild_suggest_lock_table()
                self._suggest_window._refresh_manual_bases()
            except tk.TclError:
                self._suggest_window = None

    def _undo_close_tab(self):
        """Återupprätta senast stängda plan från _closed_tabs-stacken."""
        if not self._closed_tabs:
            return
        entry = self._closed_tabs.pop()
        self._update_undo_close_menu_state()

        # Om enda fliken är tom (placeholder), återanvänd den; annars ny tab
        cur = self._current_tab()
        if (len(self.tabs) == 1 and cur is not None
                and cur.parsed is None
                and (cur._placeholder_visible
                     or not cur.paste_text.get('1.0', 'end-1c').strip())):
            tab = cur
        else:
            tab = self.add_tab(select=True)

        # Återupprätta antingen från sim_parsed (SIM-planer) eller paste_text
        sim_data = entry.get('sim_parsed')
        if sim_data:
            try:
                parsed = _dict_to_parsed_plan(sim_data)
            except Exception:
                parsed = None
            if parsed is not None:
                tab.apply_parsed(parsed)
        else:
            text = entry.get('paste_text', '')
            if text:
                prev_suppress = self._suppress_dirty
                self._suppress_dirty = True
                try:
                    tab._clear_paste_placeholder()
                    tab.paste_text.delete('1.0', 'end')
                    tab.paste_text.insert('1.0', text)
                finally:
                    self._suppress_dirty = prev_suppress
                tab.on_parse()
        fetched_at = entry.get('fetched_at')
        if isinstance(fetched_at, str) and fetched_at:
            tab.fetched_at = fetched_at
        self._mark_plans_dirty()
        self._refresh_compare_window()
        if self._suggest_window is not None:
            try:
                self._suggest_window._refresh_suggest_bases()
                self._suggest_window._rebuild_suggest_lock_table()
                self._suggest_window._refresh_manual_bases()
            except tk.TclError:
                self._suggest_window = None

    def _update_undo_close_menu_state(self):
        """Enable/disable Ångra stängning-menyposten beroende på stacken."""
        idx = getattr(self, '_undo_close_menu_index', None)
        if idx is None:
            return
        try:
            state = 'normal' if self._closed_tabs else 'disabled'
            self.file_menu.entryconfigure(idx, state=state)
        except tk.TclError:
            pass

    # ---- Drag-och-släpp av flikar ----

    def _on_tab_press(self, event):
        if self.notebook.identify(event.x, event.y) == 'label':
            try:
                self._drag_tab_index = self.notebook.index(f'@{event.x},{event.y}')
            except tk.TclError:
                self._drag_tab_index = None
        else:
            self._drag_tab_index = None

    def _on_tab_drag(self, event):
        if self._drag_tab_index is None:
            return
        self.notebook.config(cursor='exchange')

    def _on_tab_release(self, event):
        self.notebook.config(cursor='')
        src = self._drag_tab_index
        self._drag_tab_index = None
        if src is None:
            return
        try:
            target = self.notebook.index(f'@{event.x},{event.y}')
        except tk.TclError:
            return
        if target == src or not (0 <= target < len(self.tabs)):
            return
        tab = self.tabs.pop(src)
        self.tabs.insert(target, tab)
        self.notebook.insert(target, tab.frame)
        self._mark_plans_dirty()

    def _on_notebook_hover(self, event):
        """Visa tooltip med hämtningsdatum när muspekaren är över en plan-flik."""
        try:
            idx = self.notebook.index(f'@{event.x},{event.y}')
        except tk.TclError:
            idx = -1
        if idx < 0 or idx >= len(self.tabs):
            self._hide_tab_tooltip()
            return
        if idx == self._tab_tooltip_index and self._tab_tooltip_win is not None:
            return  # samma flik — behåll tooltipen
        self._hide_tab_tooltip()
        tab = self.tabs[idx]
        fetched = getattr(tab, 'fetched_at', None)
        if not fetched:
            return
        tw = tk.Toplevel(self.notebook)
        tw.wm_overrideredirect(True)
        tk.Label(
            tw, text=f'Hämtad: {fetched}',
            background='#ffffe0', relief='solid', borderwidth=1,
            font=('TkDefaultFont', 9), padx=6, pady=3,
        ).pack()
        tw.wm_geometry(f'+{event.x_root + 12}+{event.y_root + 18}')
        self._tab_tooltip_win = tw
        self._tab_tooltip_index = idx

    def _hide_tab_tooltip(self, event=None):
        if self._tab_tooltip_win is not None:
            try:
                self._tab_tooltip_win.destroy()
            except tk.TclError:
                pass
            self._tab_tooltip_win = None
        self._tab_tooltip_index = None

    def _on_notebook_right_click(self, event):
        # Identifiera om högerklicket träffade en plan
        clicked_tab = None
        try:
            idx = self.notebook.index(f'@{event.x},{event.y}')
            if 0 <= idx < len(self.tabs):
                clicked_tab = self.tabs[idx]
        except tk.TclError:
            pass

        if clicked_tab is None:
            return  # klick bredvid flikarna — inget att visa
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(
            label="Stäng plan",
            command=lambda t=clicked_tab: self.close_tab(t),
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ---- Spara / Öppna (unified format med både inställningar och planer) ----

    def _apply_settings(self, data):
        prev_suppress = self._suppress_dirty
        self._suppress_dirty = True
        try:
            if 'sparande' in data:
                self.sparande_var.set(str(data['sparande']))
            if 'growth_enabled' in data:
                self.growth_enabled_var.set(bool(data['growth_enabled']))
            if 'growth_pct' in data:
                self.growth_pct_var.set(str(data['growth_pct']))
            # Äldre filer saknar end_age → standardvärdet (inte föregående fils)
            self.end_age_var.set(str(data.get('end_age', DEFAULT_END_AGE)))
            if 'growth_mode' in data:
                mode = str(data['growth_mode'])
                if mode in ('Månadsvis', 'Årsvis'):
                    self.growth_mode_var.set(mode)
            if 'ages' in data:
                for var, val in zip(self.age_vars, data['ages']):
                    var.set(str(val))
            if 'cost_sets' in data:
                for cost_set, vals in zip(self.cost_sets, data['cost_sets']):
                    for var, val in zip(cost_set, vals):
                        var.set(str(val))
            if 'active_set' in data:
                try:
                    self.active_set_var.set(int(data['active_set']))
                except (ValueError, TypeError):
                    pass
            # Utgiftskategorier — nollställ om filen saknar dem (annars läcker
            # kategorier från föregående öppnat dokument)
            if 'expense_categories' in data:
                exp = data['expense_categories']
                self._expense_categories = exp if isinstance(exp, list) else None
            else:
                self._expense_categories = None
            # Härledningsregler för Set 2-5
            rules = data.get('derive_rules')
            if isinstance(rules, list):
                self._derive_rules = [
                    r if isinstance(r, dict) and 'mode' in r and 'value' in r else None
                    for r in (rules + [None] * NUM_COST_SETS)[:NUM_COST_SETS]
                ]
            else:
                self._derive_rules = [None] * NUM_COST_SETS
            # Sync Set 1 och lås/lås upp entries (ingen recalc — caller kör en)
            self._update_set1_from_expenses()
            self._update_set1_lock_state()
            # Uppdatera ev. öppet utgifts-fönster till nya dokumentets data
            if self._expense_window is not None:
                try:
                    self._expense_window.reload_from_app()
                except tk.TclError:
                    self._expense_window = None
        finally:
            self._suppress_dirty = prev_suppress

    def _apply_plans(self, plans):
        """plans = lista med {'paste_text': str}."""
        prev_suppress = self._suppress_dirty
        self._suppress_dirty = True
        # Töm undo-stacken — den skulle referera till planer från en annan fil
        self._closed_tabs = []
        self._update_undo_close_menu_state()
        try:
            for tab in list(self.tabs):
                self.notebook.forget(tab.frame)
            self.tabs.clear()
            self._initial_load_in_progress = True
            for i, tab_data in enumerate(plans):
                # Bara första fliken får auto-väljas; övriga annars
                # blir momentant aktiva och triggar onödig chart-rendering
                tab = self.add_tab(select=(i == 0))
                sim_data = tab_data.get('sim_parsed')
                if sim_data:
                    # SIM-plan från greedy-optimering — rekonstruera direkt.
                    try:
                        parsed = _dict_to_parsed_plan(sim_data)
                    except Exception:
                        parsed = None
                    if parsed is not None:
                        tab.apply_parsed(parsed)
                else:
                    text = tab_data.get('paste_text', '')
                    if text:
                        tab._clear_paste_placeholder()
                        tab.paste_text.insert('1.0', text)
                        tab.on_parse()
                fetched_at = tab_data.get('fetched_at')
                if isinstance(fetched_at, str) and fetched_at:
                    tab.fetched_at = fetched_at
            if not self.tabs:
                self.add_tab()
            self._initial_load_in_progress = False
        finally:
            self._suppress_dirty = prev_suppress

    def _current_tab_index(self) -> int:
        selected = self.notebook.select()
        if not selected:
            return 0
        for i, tab in enumerate(self.tabs):
            if str(tab.frame) == selected:
                return i
        return 0

    def _current_plan_name(self) -> str:
        """Returnerar plan-namnet för nuvarande aktiv flik, eller tom sträng."""
        tab = self._current_tab()
        if tab and tab.parsed and tab.parsed.plan_name:
            return tab.parsed.plan_name
        return ''

    def _select_tab_by_plan_name(self, plan_name: str) -> bool:
        """Aktivera flik vars plan_name matchar. Returnerar True om hittad."""
        if not plan_name:
            return False
        for tab in self.tabs:
            if tab.parsed and tab.parsed.plan_name == plan_name:
                self.notebook.select(tab.frame)
                tab.ensure_chart_rendered()
                return True
        return False

    def _render_current_chart(self):
        """Rendera diagrammet för aktuell flik om det är dirty."""
        selected = self.notebook.select()
        for tab in self.tabs:
            if str(tab.frame) == selected:
                tab.ensure_chart_rendered()
                return

    def _remember_state(self):
        """Skriv state-filen: last_file + active_plans + compare-state per fil."""
        state = self._read_state()
        active_plans = state.get('active_plans', {})
        if not isinstance(active_plans, dict):
            active_plans = {}
        if self._current_file:
            active_plans[self._current_file] = self._current_plan_name()
        state['last_file'] = self._current_file
        state['active_plans'] = active_plans

        # Compare-state: per fil → {plans: [namn], show_kvar: [bool, bool, bool]}
        compare = state.get('compare', {})
        if not isinstance(compare, dict):
            compare = {}
        if self._current_file and self._compare_state:
            compare[self._current_file] = self._compare_state
        state['compare'] = compare

        # Compare-fönstrets position/storlek (global, oberoende av öppen fil)
        if self._compare_window_geometry:
            state['compare_window_geometry'] = self._compare_window_geometry

        # Inkomst-vyns position/storlek
        if self._insurance_income_window_geometry:
            state['insurance_income_window_geometry'] = self._insurance_income_window_geometry

        # Månadsvis detalj-fönstrets position/storlek
        if self._monthly_window_geometry:
            state['monthly_window_geometry'] = self._monthly_window_geometry

        # Wizard-fönstrets position/storlek
        if self._minpension_wizard_geometry:
            state['minpension_wizard_geometry'] = self._minpension_wizard_geometry

        # Utgifts-fönstrets position/storlek (kategorier ligger i plan-JSON)
        if self._expense_window_geometry:
            state['expense_window_geometry'] = self._expense_window_geometry

        # Expert-läge: visa tillämpnings-dropdown (global)
        state['expert_growth_mode_visible'] = bool(
            self.expert_growth_mode_visible_var.get()
        )

        # Senast använda mappar för Spara som / Exportera PDF
        if self._last_save_dir:
            state['last_save_dir'] = self._last_save_dir
        if self._last_pdf_dir:
            state['last_pdf_dir'] = self._last_pdf_dir

        # Huvudfönstrets geometri (storlek + position)
        try:
            geom = self.root.winfo_geometry()
            if geom and 'x' in geom:
                state['main_window_geometry'] = geom
        except tk.TclError:
            pass

        # Ta bort legacy-nycklar
        state.pop('active_plan', None)
        state.pop('active_tab', None)
        try:
            with open(app_common.STATE_FILE, 'w', encoding='utf-8') as f:
                json.dump(state, f, indent=2)
        except Exception:
            pass

    def _load_compare_state(self):
        """Läs compare-state för aktuell fil från state-filen."""
        if not self._current_file:
            self._compare_state = {}
            return
        state = self._read_state()
        compare = state.get('compare', {})
        if isinstance(compare, dict):
            entry = compare.get(self._current_file, {})
            if isinstance(entry, dict):
                self._compare_state = entry
                return
        self._compare_state = {}

    def _read_state(self) -> dict:
        try:
            with open(app_common.STATE_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def _build_save_data(self) -> dict:
        settings = {
            'sparande': self.sparande_var.get(),
            'growth_enabled': self.growth_enabled_var.get(),
            'growth_pct': self.growth_pct_var.get(),
            'growth_mode': self.growth_mode_var.get(),
            'end_age': self.get_end_age(),
            'ages': [v.get() for v in self.age_vars],
            'cost_sets': [[v.get() for v in s] for s in self.cost_sets],
            'active_set': self.active_set_var.get(),
            'active_plan': self._current_plan_name(),
        }
        if self._expense_categories is not None:
            settings['expense_categories'] = self._expense_categories
        if any(r is not None for r in self._derive_rules):
            settings['derive_rules'] = self._derive_rules
        return {
            'version': 2,
            'settings': settings,
            'plans': [
                self._build_plan_save_entry(tab) for tab in self.tabs
            ],
        }

    def _build_plan_save_entry(self, tab):
        """Bygg en {paste_text, ...} dict för en flik. Om paste_text är
        en icke-parse:bar stub (tom, eller börjar med '#' som kommentar)
        sparas även parsed som 'sim_parsed' så planen kan rekonstrueras
        vid nästa load. Detta täcker SIM_FROM_-, MAN_FROM_- och demo-planer."""
        entry = {
            'paste_text': tab.paste_text.get('1.0', 'end-1c'),
        }
        if tab.fetched_at:
            entry['fetched_at'] = tab.fetched_at
        name = tab.parsed.plan_name if tab.parsed else ''
        if tab.parsed is not None and name:
            paste_stripped = entry['paste_text'].lstrip()
            is_stub = (
                not paste_stripped
                or paste_stripped.startswith('#')
                or name.startswith('SIM_FROM_')
                or name.startswith('MAN_FROM_')
            )
            if is_stub:
                entry['sim_parsed'] = _parsed_plan_to_dict(tab.parsed)
        return entry

    def _save_to(self, filename: str) -> bool:
        try:
            # Förra versionen kopieras till Säkerhetskopior/ och filen skrivs
            # via en temporär fil, så att den aldrig blir halvskriven.
            backup.save_with_backup(filename, self._build_save_data())
            self._current_file = filename
            self._remember_state()
            self._settings_dirty = False
            self._plans_dirty = False
            self._update_window_title()
            return True
        except Exception as e:
            messagebox.showerror("Fel vid sparande", str(e))
            return False

    def _apply_file_data(self, data: dict):
        """Applicera unified eller gammalt format-data på state — utan flikval."""
        if 'settings' in data:
            self._apply_settings(data['settings'])
        elif 'sparande' in data or 'ages' in data:
            self._apply_settings(data)  # gammalt settings-format
        if 'plans' in data:
            self._apply_plans(data['plans'])
        elif 'tabs' in data:
            self._apply_plans(data['tabs'])  # gammalt plans-format

    def _clear_all_tabs(self):
        """Ta bort alla flikar utan att markera dirty."""
        prev = self._suppress_dirty
        self._suppress_dirty = True
        try:
            for tab in list(self.tabs):
                self.notebook.forget(tab.frame)
            self.tabs.clear()
        finally:
            self._suppress_dirty = prev

    def _load_from(self, filename: str) -> bool:
        # Visa watch-cursor under hela laddningen (kan ta tid om många planer)
        self.root.config(cursor='watch')
        self.root.update_idletasks()
        try:
            # Försök läsa filen först — om det misslyckas behåller vi befintliga flikar
            try:
                with open(filename, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except Exception as e:
                messagebox.showerror("Fel vid läsning", str(e))
                return False
            # Spara state för den GAMLA filen så dess nuvarande flik kommer ihåg
            self._remember_state()
            # Rensa skärmen och uppdatera till tomt läge innan nya data laddas
            self._clear_all_tabs()
            self.root.update_idletasks()
            # Applicera laddad data
            self._apply_file_data(data)
            self._current_file = filename
            self._load_compare_state()
            # Aktivera flik: state-filens minne för just denna fil prioriteras,
            # annars datafilens settings.active_plan
            state = self._read_state()
            remembered = state.get('active_plans', {}).get(filename, '')
            fallback = data.get('settings', {}).get('active_plan', '')
            active_plan = remembered or fallback
            if active_plan:
                self._select_tab_by_plan_name(active_plan)
            else:
                self._render_current_chart()
            # Spara state med nya filen och dess aktiva flik
            self._remember_state()
            self._settings_dirty = False
            self._plans_dirty = False
            self._update_window_title()
            # Köade <<Modified>>-events kan annars sätta dirty efter att vi rensat.
            self.root.after_idle(self._post_load_cleanup)
            return True
        finally:
            self.root.config(cursor='')

    def _post_load_cleanup(self):
        self._settings_dirty = False
        self._plans_dirty = False
        for tab in self.tabs:
            tab.paste_text.edit_modified(False)
        self._update_window_title()

    def _apply_default_settings(self) -> bool:
        """Läs in grundinställningarna (bara inställningar, inga planer) från
        demo-filen som följer med appen. Används när ingen fil återöppnas vid
        start. Filen blir inte aktuellt dokument. Returnerar True om
        inställningar hittades."""
        base = _app_dir()
        candidates = (
            os.path.join(base, 'demo_planer.json'),           # exe-distribution
            os.path.join(base, 'Saved', 'demo_planer.json'),  # källkod, byggd
            os.path.join(base, 'templates', 'demo_settings.json'),
        )
        for path in candidates:
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            settings = data.get('settings', data)
            if not isinstance(settings, dict) or 'sparande' not in settings:
                continue
            self._apply_settings(settings)
            return True
        return False

    def _try_auto_load(self) -> bool:
        state = self._read_state()
        path = state.get('last_file')
        if not path or not os.path.exists(path):
            return False
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            return False
        self._apply_file_data(data)
        self._current_file = path
        self._load_compare_state()
        # Bestäm aktiv flik från state.active_plans[path], annars datafilens, annars legacy
        active_plans = state.get('active_plans', {})
        if isinstance(active_plans, dict):
            remembered = active_plans.get(path, '')
        else:
            remembered = ''
        active_plan = (
            remembered
            or data.get('settings', {}).get('active_plan', '')
            or state.get('active_plan', '')  # legacy single-value
        )
        if active_plan and self._select_tab_by_plan_name(active_plan):
            return True
        # Backward-compat: gammalt index-baserat active_tab
        active_tab = state.get('active_tab')
        if isinstance(active_tab, int) and 0 <= active_tab < len(self.tabs):
            self.notebook.select(self.tabs[active_tab].frame)
        self._render_current_chart()
        return True

    def on_save_as(self):
        initial_dir = self._last_save_dir
        if not initial_dir and self._current_file:
            initial_dir = os.path.dirname(self._current_file)
        filename = filedialog.asksaveasfilename(
            defaultextension='.json',
            filetypes=[('JSON', '*.json')],
            initialfile=os.path.basename(self._current_file) if self._current_file else 'min_plan.json',
            initialdir=initial_dir if initial_dir and os.path.isdir(initial_dir) else None,
        )
        if not filename:
            return False
        if self._save_to(filename):
            self._last_save_dir = os.path.dirname(filename)
            self._remember_state()
            messagebox.showinfo("Sparat", f"Sparad:\n{filename}")
            return True
        return False

    def on_save_quick(self):
        """Spara till nuvarande fil. Om ingen är öppen, kör 'Spara som...'."""
        if not self._current_file:
            return self.on_save_as()
        return self._save_to(self._current_file)

    def on_load(self):
        # Fråga om osparade ändringar innan ny fil laddas
        if self._settings_dirty or self._plans_dirty:
            if not self._confirm_unsaved_before_load():
                return
        filename = filedialog.askopenfilename(
            filetypes=[('JSON', '*.json'), ('Alla filer', '*.*')],
        )
        if not filename:
            return
        if self._load_from(filename):
            self._after_backup_loaded(filename)

    def on_open_backup(self):
        """Öppna en säkerhetskopia av nuvarande fil (eller välj fritt)."""
        if self._settings_dirty or self._plans_dirty:
            if not self._confirm_unsaved_before_load():
                return
        initial_dir = None
        if self._current_file:
            folder = backup.backup_dir_for(self._current_file)
            if os.path.isdir(folder):
                initial_dir = folder
            if not backup.list_backups(self._current_file):
                messagebox.showinfo(
                    "Säkerhetskopior",
                    "Det finns inga säkerhetskopior av "
                    f"{os.path.basename(self._current_file)} ännu.\n\n"
                    "En kopia av förra versionen sparas automatiskt i mappen "
                    f"'{backup.BACKUP_DIR_NAME}' bredvid filen varje gång du "
                    "sparar.",
                    parent=self.root,
                )
                return
        filename = filedialog.askopenfilename(
            title='Öppna säkerhetskopia',
            initialdir=initial_dir,
            filetypes=[('JSON', '*.json'), ('Alla filer', '*.*')],
        )
        if not filename:
            return
        if self._load_from(filename):
            self._after_backup_loaded(filename)

    def _after_backup_loaded(self, filename: str):
        """Är den öppnade filen en säkerhetskopia: koppla den till
        originalfilen så att Spara återställer den (nuvarande version av
        originalet säkerhetskopieras då först)."""
        original = backup.original_for_backup(filename)
        if not original:
            return
        self._current_file = original
        when = backup.backup_time(filename)
        when_txt = when.strftime('%Y-%m-%d %H:%M') if when else '?'

        def mark():
            # Körs efter _post_load_cleanup, som annars nollställer dirty
            self._plans_dirty = True
            self._settings_dirty = True
            self._update_window_title()
            self._remember_state()
            messagebox.showinfo(
                "Säkerhetskopia öppnad",
                f"Säkerhetskopian från {when_txt} är öppnad.\n\n"
                f"Välj Spara för att återställa den till "
                f"{os.path.basename(original)}. Den nuvarande versionen av "
                "filen sparas då först som en ny säkerhetskopia, så inget "
                "går förlorat.\n\n"
                "Vill du inte återställa: öppna originalfilen igen utan att "
                "spara.",
                parent=self.root,
            )
        self.root.after_idle(mark)

    def _confirm_unsaved_before_load(
        self, discard_label: str = 'Öppna utan att spara',
    ) -> bool:
        """Hantera osparade ändringar innan ny fil laddas/skapas/stängs.
        Returnerar True om det är OK att fortsätta, False om operationen avbryts."""
        if self._settings_dirty and self._plans_dirty:
            what = "Inställningar och planer"
        elif self._settings_dirty:
            what = "Inställningar"
        else:
            what = "Planer"
        file_part = ''
        if self._current_file:
            name = os.path.basename(self._current_file)
            if name.lower().endswith('.json'):
                name = name[:-5]
            file_part = f"\nFil: {name}"
        msg = (
            f"{what} har osparade ändringar.{file_part}\n\n"
            "Vad vill du göra?"
        )
        choice = self._confirm_exit_dialog(
            msg,
            save_label='Spara först',
            discard_label=discard_label,
        )
        if choice == 'cancel':
            return False
        if choice == 'save':
            if not self.on_save_quick():
                return False  # save avbruten
        return True

    # ---- Stängningshantering med osparade ändringar ----

    def _confirm_exit_dialog(
        self,
        message: str,
        save_label: str = 'Spara och stäng',
        discard_label: str = 'Stäng utan att spara',
    ) -> str:
        """Visa modal dialog och returnera 'save', 'discard' eller 'cancel'."""
        dialog = tk.Toplevel(self.root)
        dialog.title("Osparade ändringar")
        dialog.transient(self.root)
        dialog.resizable(False, False)

        result = {'value': 'cancel'}

        main = ttk.Frame(dialog, padding=20)
        main.pack()
        ttk.Label(main, text=message, wraplength=420, justify='left').pack(
            anchor='w', pady=(0, 16),
        )

        btn_frame = ttk.Frame(main)
        btn_frame.pack(fill='x')

        def choose(value):
            result['value'] = value
            dialog.destroy()

        ttk.Button(btn_frame, text=save_label,
                   command=lambda: choose('save')).pack(side='left', padx=4)
        ttk.Button(btn_frame, text=discard_label,
                   command=lambda: choose('discard')).pack(side='left', padx=4)
        ttk.Button(btn_frame, text="Avbryt",
                   command=lambda: choose('cancel')).pack(side='right', padx=4)

        dialog.bind('<Escape>', lambda e: choose('cancel'))
        dialog.protocol('WM_DELETE_WINDOW', lambda: choose('cancel'))
        dialog.grab_set()

        center_dialog_on_parent(dialog, self.root)

        dialog.focus_set()
        self.root.wait_window(dialog)
        return result['value']

    def _on_close(self):
        """Fönsterstängningshandler — fråga om osparade ändringar."""
        # Fånga sub-fönsters aktuella position/storlek om de fortfarande är
        # öppna, så geometrin sparas även när appen avslutas direkt
        if self._compare_window is not None:
            try:
                self._compare_window_geometry = self._compare_window.top.geometry()
            except tk.TclError:
                pass
        if self._insurance_income_window is not None:
            try:
                self._insurance_income_window_geometry = self._insurance_income_window.top.geometry()
            except tk.TclError:
                pass
        if self._monthly_window is not None:
            try:
                self._monthly_window_geometry = self._monthly_window.top.geometry()
            except tk.TclError:
                pass
        if self._minpension_wizard is not None:
            try:
                self._minpension_wizard_geometry = self._minpension_wizard.top.geometry()
            except tk.TclError:
                pass
        if self._expense_window is not None:
            try:
                self._expense_window_geometry = self._expense_window.top.geometry()
            except tk.TclError:
                pass
        if self._suggest_window is not None:
            # Suggest sparar sin geometri i state direkt vid close, men vi
            # anropar _on_close här också för att spara aktuellt läge om
            # användaren stänger appen med Föreslå-fönstret fortfarande öppet.
            try:
                self._suggest_window._on_close()
            except tk.TclError:
                pass

        if not self._settings_dirty and not self._plans_dirty:
            self._remember_state()
            self.root.destroy()
            return

        if self._settings_dirty and self._plans_dirty:
            what = "Inställningar och planer"
        elif self._settings_dirty:
            what = "Inställningar"
        else:
            what = "Planer"
        file_part = ''
        if self._current_file:
            name = os.path.basename(self._current_file)
            if name.lower().endswith('.json'):
                name = name[:-5]
            file_part = f"\nFil: {name}"
        msg = f"{what} har osparade ändringar.{file_part}\n\nVad vill du göra?"

        choice = self._confirm_exit_dialog(msg)

        if choice == 'cancel':
            return  # avbryt stängning

        if choice == 'save':
            if not self.on_save_quick():
                return  # användaren avbröt save → avbryt stängning

        # 'discard' eller save lyckades
        self._remember_state()
        self.root.destroy()


def _ensure_std_streams():
    """När appen startas med pythonw.exe eller från en genväg finns ingen
    konsol och sys.stdout/stderr kan vara None. Alla print()-anrop kraschar
    då tyst vid startup. Redirect:a till /dev/null (os.devnull) så att
    programmet kör vidare oberoende av hur det startats."""
    import os
    devnull = None
    for stream in ('stdout', 'stderr'):
        if getattr(sys, stream, None) is None:
            if devnull is None:
                devnull = open(os.devnull, 'w', encoding='utf-8')
            setattr(sys, stream, devnull)


def _install_crash_logger():
    """Under pythonw.exe finns ingen konsol — tysta krascher är omöjliga
    att debugga. Logga oväntade undantag till en fil bredvid appen så
    användaren ser vad som gick fel."""
    import os
    import traceback
    log_path = os.path.join(_app_dir(), 'pension_planner_error.log')

    def _hook(exc_type, exc_value, exc_tb):
        try:
            from datetime import datetime
            with open(log_path, 'a', encoding='utf-8') as f:
                f.write(f'--- {datetime.now().isoformat()} ---\n')
                traceback.print_exception(
                    exc_type, exc_value, exc_tb, file=f,
                )
                f.write('\n')
        except Exception:
            pass
        # Visa också som popup så användaren märker att något gick fel
        try:
            import tkinter as _tk
            from tkinter import messagebox as _mb
            _root = _tk.Tk()
            _root.withdraw()
            _mb.showerror(
                'Pension Planner: fel',
                f'Ett fel inträffade. Loggat till:\n{log_path}\n\n'
                f'{exc_type.__name__}: {exc_value}',
            )
            _root.destroy()
        except Exception:
            pass

    sys.excepthook = _hook


def _startup_log(msg):
    """Skriv startup-progress till fil så vi kan diagnostisera hängande
    processer utan konsol."""
    import os
    try:
        p = os.path.join(_app_dir(), 'pension_planner_startup.log')
        from datetime import datetime
        with open(p, 'a', encoding='utf-8') as f:
            f.write(f'{datetime.now().isoformat()}  {msg}\n')
    except Exception:
        pass


def main():
    _ensure_std_streams()
    _install_crash_logger()
    _startup_log(f'START pid={__import__("os").getpid()} argv={sys.argv}')
    parser = argparse.ArgumentParser(description='Pension Planner')
    parser.add_argument(
        '--display', type=int, default=None, metavar='N',
        help='Skärmnummer att starta på när ingen fönsterposition finns '
             'sparad (Windows DISPLAY-nummer; kör --list-displays för att '
             'se vilka som finns)',
    )
    parser.add_argument(
        '--list-displays', action='store_true',
        help='Skriv ut alla skärmar med deras nummer och position, avsluta sedan',
    )
    args = parser.parse_args()
    _startup_log(f'args parsed: display={args.display}')

    if args.list_displays:
        _print_monitor_list()
        return

    _startup_log('creating Tk root')
    root = tk.Tk()
    _startup_log('creating PensionPlannerApp')
    app = PensionPlannerApp(root)
    _startup_log('app created')
    # --display gäller bara när det inte finns någon ihågkommen position
    # (första start, eller om den sparade skärmen inte längre finns) —
    # annars skulle fönstret alltid hamna på samma ställe.
    if args.display is not None and not app._main_position_restored:
        _startup_log(f'moving to display {args.display}')
        _move_to_display(root, args.display)
    _startup_log('entering mainloop')
    root.mainloop()
    _startup_log('END')


if __name__ == '__main__':
    main()
