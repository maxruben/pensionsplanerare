"""Guidad wizard för att hämta data från minpension.se via Chrome remote-debugging.

Kompletterar det manuella paste-flödet i pension_planner. Wizarden styr
användaren steg-för-steg:

1. Starta Chrome (med remote-debugging-port=9222 + isolerad profil)
2. Logga in + navigera till plan + expandera detaljer (manuellt)
3. Hämta data (direkt via Chrome DevTools Protocol, se cdp_client.py)
4. Bekräfta preview + klistra in i ny eller aktiv flik

Endast en knapp är aktiv åt gången enligt aktuellt steg i state-maskinen.

Tidigare användes Selenium, men det kräver chromedriver.exe och
selenium-manager.exe som Windows Smart App Control blockerar.
"""

import json
import os
import socket
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from cdp_client import (
    CdpError, CdpPage, activate_page, close_page, connect_best_page,
    list_pages, new_page,
)

REMOTE_DEBUG_PORT = 9222


def _app_dir() -> str:
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def find_chrome_path() -> str:
    """Hitta chrome.exe via standardplatser på Windows. Returnerar tom sträng om ej hittad."""
    if sys.platform != 'win32':
        # Linux/macOS — stöds inte av startknappen; starta Chrome manuellt
        # med --remote-debugging-port så återanvänder wizarden sessionen.
        return ''
    candidates = [
        os.path.expandvars(r'%PROGRAMFILES%\Google\Chrome\Application\chrome.exe'),
        os.path.expandvars(r'%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe'),
        os.path.expandvars(r'%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe'),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return ''


def is_port_open(port: int, host: str = '127.0.0.1') -> bool:
    """Snabb-check: lyssnar något på given port?"""
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except (OSError, ConnectionError):
        return False


def _show_error_copyable(parent, title: str, text: str):
    """Modal felmeddelandedialog där texten är markerbar+kopierbar.

    Ersätter messagebox.showerror för wizardens fel — användbart vid
    CDP-fel eller långa exception-texter som man vill kopiera till
    en bug-rapport eller felsökning.
    """
    top = tk.Toplevel(parent)
    top.title(title)
    top.transient(parent)
    outer = ttk.Frame(top, padding=12)
    outer.pack(fill='both', expand=True)
    outer.columnconfigure(0, weight=1)
    outer.rowconfigure(1, weight=1)

    # Rubrik-rad med ikon + titel
    header = ttk.Frame(outer)
    header.grid(row=0, column=0, sticky='w', pady=(0, 8))
    ttk.Label(
        header, text='⚠', font=('TkDefaultFont', 22),
        foreground='#c33',
    ).pack(side='left', padx=(0, 8))
    ttk.Label(
        header, text=title, font=('TkDefaultFont', 11, 'bold'),
    ).pack(side='left')

    # Text-widget med fel-innehållet (markerbar, kopierbar)
    text_widget = tk.Text(
        outer, wrap='word', height=8, width=64,
        relief='solid', borderwidth=1,
        font=('TkDefaultFont', 9),
        background='#fafafa',
    )
    text_widget.insert('1.0', text)
    text_widget.grid(row=1, column=0, sticky='nsew', pady=(0, 8))
    sb = ttk.Scrollbar(outer, orient='vertical', command=text_widget.yview)
    sb.grid(row=1, column=1, sticky='ns')
    text_widget.configure(yscrollcommand=sb.set)

    # Knapp-rad
    btns = ttk.Frame(outer)
    btns.grid(row=2, column=0, columnspan=2, sticky='ew')

    def copy_to_clipboard():
        top.clipboard_clear()
        top.clipboard_append(text)
        top.update()

    ttk.Button(btns, text='Kopiera allt', command=copy_to_clipboard).pack(side='left')
    ttk.Button(btns, text='OK', command=top.destroy).pack(side='right')

    # Centrera på parent
    top.update_idletasks()
    parent.update_idletasks()
    try:
        px = parent.winfo_rootx() + (parent.winfo_width() // 2) - (top.winfo_width() // 2)
        py = parent.winfo_rooty() + (parent.winfo_height() // 2) - (top.winfo_height() // 2)
        top.geometry(f'+{max(0, px)}+{max(0, py)}')
    except tk.TclError:
        pass

    # Modal
    top.grab_set()
    text_widget.focus_set()
    # Bind Ctrl+C för att kopiera markering (även om Text-widgeten är "skrivbar")
    text_widget.bind('<Escape>', lambda e: top.destroy())
    parent.wait_window(top)


def _expand_all_details(page):
    """Klicka alla kollapsade kategorirader på minpension.se så detaljerna blir synliga.

    minpension.se använder Angular-driven uppvikning utan `aria-expanded`.
    Expand-knappen `button.table-cell__button` med aria-label innehållande
    "Fäll ut" finns ENDAST på kollapsade expanderbara rader. Vi klickar bara
    kategori-nivån (knappar med högst en `<app-prognos-table-row>`-förfader):
    efter det syns de enskilda försäkringsraderna med belopp per försäkring
    och (i sidans kod) deras försäkringsnummer. Försäkringsraderna har inga
    egna "Fäll ut"-knappar.

    Klicken görs som riktiga musklick via CDP (Angular ignorerar ofta
    syntetiska JS-klick med `isTrusted: false`), med JS-click som reserv.
    Returnerar (antal klick, diagnostiklogg).
    """
    import time

    # Märk kategori-knapparna med ett index så att vi kan klicka dem en i taget.
    js_mark_category_expand_buttons = r"""
    function tableRowDepth(el) {
        let depth = 0;
        let cur = el;
        while (cur && cur !== document.body) {
            if (cur.tagName === 'APP-PROGNOS-TABLE-ROW') depth++;
            cur = cur.parentElement;
        }
        return depth;
    }
    document.querySelectorAll('[data-pp-expand]').forEach(
        el => el.removeAttribute('data-pp-expand'));
    const all = document.querySelectorAll(
        'button.table-cell__button[aria-label*="Fäll ut"]'
    );
    // Ingen fallback — 0 träffar betyder att kategorierna redan är utfällda.
    const filtered = Array.from(all).filter(btn => tableRowDepth(btn) <= 1);
    filtered.forEach((btn, i) => btn.setAttribute('data-pp-expand', String(i)));
    const debug = Array.from(all).slice(0, 3).map((btn, i) => {
        const row = btn.closest('.table-inner-row--clickable');
        const label = row ? row.querySelector('app-prognos-table-row-label') : null;
        return {
            i: i,
            depth: tableRowDepth(btn),
            labelText: label ? label.textContent.replace(/\s+/g, ' ').trim().slice(0, 40) : '<no-label>',
        };
    });
    return {totalFound: all.length, afterFilter: filtered.length, debug: debug};
    """

    rounds_log = []
    methods_used = {}  # metod → räknare för diagnostik
    try:
        res = page.execute(js_mark_category_expand_buttons) or {}
    except CdpError:
        return 0, ['kunde inte leta expand-knappar']
    n_found = res.get('afterFilter', 0)
    rounds_log.append(
        f'init: {res.get("totalFound", 0)} totala "Fäll ut"-knappar, '
        f'{n_found} efter filter'
    )
    for d in res.get('debug') or []:
        rounds_log.append(
            f'btn[{d["i"]}]: depth={d["depth"]}, label="{d["labelText"]}"'
        )
    def _is_expanded(i):
        """True när knappen inte längre är 'Fäll ut' (raden har fällts ut)."""
        return bool(page.execute(f"""
            const b = document.querySelector('[data-pp-expand="{i}"]');
            return !b || !(b.getAttribute('aria-label') || '').includes('Fäll ut');
        """))

    def _wait_expanded(i, timeout=1.5):
        end = time.time() + timeout
        while time.time() < end:
            if _is_expanded(i):
                return True
            time.sleep(0.1)
        return False

    # Ett klick träffar ibland fel om sidan fortfarande rör sig efter
    # föregående utfällning (animation) — vänta därför tills varje rad
    # verkligen är utfälld, och försök igen annars.
    clicked = 0
    failed = 0
    for i in range(n_found):
        done = False
        for attempt in ('mouse', 'mouse', 'js.click'):
            try:
                if attempt == 'js.click':
                    page.execute(
                        f"const b = document.querySelector('[data-pp-expand=\"{i}\"]');"
                        " if (b) b.click(); return true;"
                    )
                    method = 'js.click'
                else:
                    method = page.click_selector(f'[data-pp-expand="{i}"]')
                    if not method:
                        # Knappen saknar yta — klicka den klickbara raden
                        method = page.click_selector(
                            f'.table-inner-row--clickable:has([data-pp-expand="{i}"])'
                        )
                if method and _wait_expanded(i):
                    methods_used[method] = methods_used.get(method, 0) + 1
                    done = True
                    break
            except CdpError:
                pass
            time.sleep(0.3)
        if done:
            clicked += 1
        else:
            failed += 1
    rounds_log.append(
        f'varv 1: {n_found} expand-knappar, {clicked} utfällda'
        + (f', {failed} misslyckades' if failed else '')
    )
    if methods_used:
        methods_summary = ', '.join(f'{k}={v}' for k, v in methods_used.items())
        rounds_log.append(f'metoder: {methods_summary}')
    if clicked:
        time.sleep(0.5)  # Vänta på animation
    return clicked, rounds_log


class MinpensionWizard:
    """Toplevel-baserad wizard. Skapas via PensionPlannerApp._open_minpension_wizard."""

    STEPS = ('start_chrome', 'wait_login', 'plan_selection', 'fetch', 'confirm')
    STEP_TITLES = {
        'start_chrome': 'Steg 1 av 4: Starta Chrome',
        'wait_login': 'Steg 2 av 4: Logga in och förbered data',
        'plan_selection': 'Steg 2 av 4: Välj plan från listan',
        'fetch': 'Steg 3 av 4: Hämtar data',
        'confirm': 'Steg 4 av 4: Granska och använd',
    }

    def __init__(self, app):
        self.app = app
        self.state = 'start_chrome'
        self.chrome_proc = None  # subprocess.Popen-handle
        self.fetched_text = ''
        self._driver = None  # cachad CdpPage (anslutning till en Chrome-flik)
        self._plan_list = None  # plan-namn från "Dina planer"-sidan om scrapad
        # Chrome-target-id:n när vi använder ny-flik-flödet från plan-listan
        self._list_tab_handle = None
        self._scrape_tab_handle = None
        # Planens URL i plan-listan om planen valdes där (för "Hämta igen");
        # None om användaren själv öppnade planen i Chrome
        self._last_plan_url = None
        self.top = tk.Toplevel(app.root)
        self.top.title("Hämta från minpension.se")
        self._apply_initial_geometry()
        self.top.transient(app.root)
        self.top.protocol('WM_DELETE_WINDOW', self._on_close)
        self._build_ui()
        # Hoppa över Steg 1 om Chrome redan körs med debug-porten (återanvänd session)
        if is_port_open(REMOTE_DEBUG_PORT):
            self.state = 'wait_login'
            self._reusing_session = True
        else:
            self._reusing_session = False
        self._update_state()

    def _apply_initial_geometry(self):
        """Återställ sparad geometri om sådan finns, annars centrera på
        huvudfönstrets skärm (viktigt vid multi-monitor)."""
        saved = getattr(self.app, '_minpension_wizard_geometry', None)
        if isinstance(saved, str) and 'x' in saved:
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
        cw, ch = 720, 680
        x = main_x + max(0, (main_w - cw) // 2)
        y = main_y + max(0, (main_h - ch) // 2)
        self.top.geometry(f'{cw}x{ch}+{x}+{y}')

    def _build_ui(self):
        outer = ttk.Frame(self.top, padding=12)
        outer.pack(fill='both', expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)
        self._outer = outer  # spara för dynamiska weight-justeringar

        self.step_label = ttk.Label(
            outer, text='', font=('TkDefaultFont', 11, 'bold'),
        )
        self.step_label.grid(row=0, column=0, sticky='w', pady=(0, 6))

        # Instruktionstext (multiline)
        instr_frame = ttk.Frame(outer)
        instr_frame.grid(row=1, column=0, sticky='nsew', pady=(0, 8))
        instr_frame.columnconfigure(0, weight=1)
        instr_frame.rowconfigure(0, weight=1)
        self.instr = tk.Text(
            instr_frame, wrap='word', height=10, relief='flat',
            background=self.top.cget('background'),
            font=('TkDefaultFont', 10),
        )
        self.instr.grid(row=0, column=0, sticky='nsew')
        self.instr.config(state='disabled')

        # Plan-väljare (visas bara i plan_selection-state) — sökfält + stor
        # listbox med alla planer synliga. Sökfältet filtrerar listan medan
        # man skriver (mönster: combobox med synlig lista, gammal Win-stil).
        self.plan_select_frame = ttk.Frame(outer)
        # Sökfält
        filter_row = ttk.Frame(self.plan_select_frame)
        filter_row.pack(fill='x', pady=(0, 4))
        ttk.Label(
            filter_row, text='Sök plan:',
            font=('TkDefaultFont', 9, 'bold'),
        ).pack(side='left')
        self.plan_filter_var = tk.StringVar()
        self.plan_filter_entry = ttk.Entry(
            filter_row, textvariable=self.plan_filter_var,
        )
        self.plan_filter_entry.pack(
            side='left', fill='x', expand=True, padx=(6, 0),
        )
        self.plan_filter_var.trace_add('write', self._on_plan_filter_change)
        # Pil-ner i sökfältet → flytta fokus till listbox
        self.plan_filter_entry.bind(
            '<Down>', lambda e: self._focus_listbox_top(),
        )
        # Enter i sökfältet = välj första matchen
        self.plan_filter_entry.bind(
            '<Return>', lambda e: self._select_and_fetch(),
        )
        # Listbox + scrollbar
        listbox_row = ttk.Frame(self.plan_select_frame)
        listbox_row.pack(fill='both', expand=True, pady=(0, 0))
        self.plan_listbox = tk.Listbox(
            listbox_row, height=20, width=70, selectmode='browse',
            activestyle='dotbox', exportselection=False,
        )
        self.plan_listbox.pack(side='left', fill='both', expand=True)
        plan_sb = ttk.Scrollbar(
            listbox_row, orient='vertical', command=self.plan_listbox.yview,
        )
        plan_sb.pack(side='left', fill='y')
        self.plan_listbox.config(yscrollcommand=plan_sb.set)
        # Dubbelklick / Enter = direkt val
        self.plan_listbox.bind('<Double-Button-1>', lambda e: self._select_and_fetch())
        self.plan_listbox.bind('<Return>', lambda e: self._select_and_fetch())
        # Indexes som mappar listbox-rader till self._plan_list-index
        self._filtered_indices = []
        self.plan_select_frame.grid(row=2, column=0, sticky='nsew', pady=(0, 6))
        outer.rowconfigure(2, weight=1)  # plan-frame får växa
        self.plan_select_frame.grid_remove()  # gömd som default

        # Status-rad
        self.status_label = ttk.Label(
            outer, text='', foreground='#666',
            font=('TkDefaultFont', 9),
        )
        self.status_label.grid(row=3, column=0, sticky='w', pady=(0, 8))

        # Knapp-rad
        btn_row = ttk.Frame(outer)
        btn_row.grid(row=4, column=0, sticky='ew')
        btn_row.columnconfigure(0, weight=1)

        # Sekvens-knapp (en åt gången, ändrar text per steg)
        self.action_btn = ttk.Button(
            btn_row, text='', command=self._on_action,
        )
        self.action_btn.pack(side='left')

        # Confirm-läget har två knappar — visas/döljs efter state
        self.confirm_new_btn = ttk.Button(
            btn_row, text='Använd → ny flik',
            command=lambda: self._apply_to_tab(new=True),
        )
        self.confirm_replace_btn = ttk.Button(
            btn_row, text='Använd → ersätt aktiv flik',
            command=lambda: self._apply_to_tab(new=False),
        )
        # Visas bara när planen redan finns i en flik: den gamla döps om
        # med hämtningsdatum och den nya läggs i en egen flik
        self.confirm_keep_btn = ttk.Button(
            btn_row, text='Använd → Behåll den gamla',
            command=lambda: self._apply_to_tab(new=False, keep_old=True),
        )

        # Avbryt-knapp till höger (alltid synlig)
        self.cancel_btn = ttk.Button(
            btn_row, text='Avbryt', command=self._on_close,
        )
        self.cancel_btn.pack(side='right')

    # ---- State machine ----

    def _set_instructions(self, text: str, warning: str = ''):
        """Visa instruktionstext; en ev. varning visas först i röd ruta."""
        self.instr.config(state='normal')
        self.instr.delete('1.0', 'end')
        if warning:
            self.instr.tag_configure(
                'warning', foreground='#8a1c1c', background='#fdecea',
                font=('TkDefaultFont', 10, 'bold'),
                lmargin1=6, lmargin2=6, rmargin=6, spacing1=4, spacing3=4,
            )
            self.instr.insert('1.0', warning.rstrip('\n') + '\n', ('warning',))
            self.instr.insert('end', '\n')
        self.instr.insert('end', text)
        self.instr.config(state='disabled')

    def _update_state(self):
        self.step_label.config(text=self.STEP_TITLES[self.state])
        # Dölj confirm-knapparna som default
        self.confirm_new_btn.pack_forget()
        self.confirm_replace_btn.pack_forget()
        self.confirm_keep_btn.pack_forget()
        self.action_btn.pack(side='left')
        # Visa plan-väljaren bara i plan_selection-state, och låt den växa då
        if self.state == 'plan_selection':
            self.plan_select_frame.grid()
            self._outer.rowconfigure(1, weight=0)  # instr krymper
            self._outer.rowconfigure(2, weight=1)  # plan-frame växer
        else:
            self.plan_select_frame.grid_remove()
            self._outer.rowconfigure(1, weight=1)  # instr växer
            self._outer.rowconfigure(2, weight=0)
        # Justera instruktionshöjden per state — annars syns onödigt mycket
        # blankt utrymme när texten är kort
        instr_heights = {
            'start_chrome': 5, 'wait_login': 6, 'plan_selection': 4,
            'fetch': 3, 'confirm': 20,
        }
        self.instr.config(height=instr_heights.get(self.state, 10))

        if self.state == 'start_chrome':
            self._set_instructions(
                "Detta öppnar en separat Chrome-instans med en isolerad profil "
                "(påverkar inte din vanliga Chrome). Sidan minpension.se öppnas "
                "automatiskt.\n\n"
                "Klicka 'Starta Chrome' nedan."
            )
            self.action_btn.config(text='Starta Chrome', state='normal')
            self.status_label.config(text='')

        elif self.state == 'wait_login':
            if getattr(self, '_no_plan_error', False):
                # Återgång efter misslyckad hämtning — varken plan eller lista
                self._no_plan_error = False
                self._set_instructions(
                    "❌ Ingen uttagsplan eller lista med uttagsplaner hittades på "
                    "Chrome-flikens nuvarande sida.\n\n"
                    "Navigera antingen till en specifik uttagsplan, eller till "
                    "'Dina planer'-listan (där du ser alla dina sparade planer).\n\n"
                    "Klicka 'Fortsätt till hämtning' när du är på rätt sida."
                )
                self.action_btn.config(text='Fortsätt till hämtning', state='normal')
                self.status_label.config(text='Väntar på plan- eller lista-sida…')
            elif getattr(self, '_reusing_session', False):
                self._set_instructions(
                    "Befintlig Chrome-session hittades på port "
                    f"{REMOTE_DEBUG_PORT} — återanvänder den utan ny inloggning.\n\n"
                    "Navigera till 'Dina planer'-sidan i Chrome om du inte "
                    "redan är där.\n\n"
                    "Klicka 'Fortsätt' så listar wizarden dina planer."
                )
                self.action_btn.config(text='Fortsätt', state='normal')
                self.status_label.config(
                    text=f'Återanvänder Chrome-session på port {REMOTE_DEBUG_PORT}',
                )
            else:
                self._set_instructions(
                    "Logga in med BankID i Chrome-fönstret som öppnades.\n\n"
                    "Du landar på 'Dina planer'-sidan automatiskt efter "
                    "inloggning.\n\n"
                    "Klicka 'Klar med inloggning' så listar wizarden dina planer."
                )
                self.action_btn.config(text='Klar med inloggning', state='normal')
                self.status_label.config(
                    text=f'Lyssnar på Chrome via remote-debugging-port {REMOTE_DEBUG_PORT}…',
                )

        elif self.state == 'plan_selection':
            n = len(self._plan_list or [])
            self._set_instructions(
                f"Hittade {n} planer på sidan. Sök eller välj en i listan "
                "(dubbelklick eller Enter = direkt val). 'Hämta vald plan' "
                "navigerar till planen i Chrome och fortsätter automatiskt."
            )
            self.action_btn.config(text='Hämta vald plan', state='normal')
            self.status_label.config(text='')
            # Rensa filter och fyll listbox
            self.plan_filter_var.set('')
            matched_active = self._populate_plan_listbox()
            # Om aktiv plan hittades i listan → fokus i listboxen så pil
            # upp/ner direkt bläddrar. Annars fokus i sökfältet så man kan
            # börja skriva.
            if matched_active:
                self.top.after(50, self.plan_listbox.focus_set)
            else:
                self.top.after(50, self.plan_filter_entry.focus_set)

        elif self.state == 'fetch':
            self._set_instructions(
                "Hämtar data från aktiv Chrome-flik och expanderar kategorierna…\n\n"
                "Det går nästa gång snabbare när anslutningen redan är etablerad."
            )
            # Knappen behövs inte här — fetch triggas automatiskt efter steg 2
            self.action_btn.pack_forget()
            self.status_label.config(text='')

        elif self.state == 'confirm':
            n = len(self.fetched_text)
            expanded = getattr(self, '_expanded_count', 0)
            # Tolka direkt — sparar inget mer parse-arbete senare och låter
            # oss visa rik sammanfattning istället för rå textsnutt.
            try:
                from parsing import parse_minpension_text
                parsed = parse_minpension_text(self.fetched_text)
            except Exception:
                parsed = None
            plan_name = (parsed.plan_name if parsed else '') or '<okänt>'

            # Hitta ev. befintlig flik med samma plan-namn → visa bara
            # relevant knapp ("Ersätt befintlig" eller "Ny flik")
            self._matching_tab = None
            if plan_name and plan_name != '<okänt>':
                for tab in self.app.tabs:
                    if tab.parsed and tab.parsed.plan_name == plan_name:
                        self._matching_tab = tab
                        break

            # Om inga planer är inlästa alls (t.ex. efter Arkiv → Ny) — använd
            # den tomma fliken direkt istället för att skapa en ny.
            self._empty_tab_to_reuse = None
            if self._matching_tab is None:
                if self.app.tabs and all(t.parsed is None for t in self.app.tabs):
                    self._empty_tab_to_reuse = (
                        self.app._current_tab() or self.app.tabs[0]
                    )

            if self._matching_tab is not None:
                old_name = self.app.old_plan_name_for(self._matching_tab)
                action_msg = (
                    f"Planen '{plan_name}' finns redan i en öppen flik.\n"
                    "• Ersätt befintlig: den gamla planen skrivs över.\n"
                    "• Behåll den gamla: den gamla planen döps om till "
                    f"'{old_name}' och den nya läggs i en egen flik, så att "
                    "du kan jämföra dem."
                )
            elif self._empty_tab_to_reuse is not None:
                action_msg = (
                    "Inga planer är inlästa — klicka för att lägga in "
                    f"'{plan_name}' i den tomma fliken."
                )
            else:
                action_msg = (
                    f"Planen '{plan_name}' finns inte i någon öppen flik. "
                    "Klicka för att skapa en ny flik."
                )

            summary = self._format_plan_summary(parsed, n, expanded)
            try:
                from fetch_compare import fetch_problems
                problems = fetch_problems(parsed)
            except Exception:
                problems = []
            warning = ''
            if problems:
                warning = (
                    '⚠ Hämtningen verkar ofullständig\n'
                    + '\n'.join(f'• {p}' for p in problems)
                    + '\nKlicka "Hämta igen". Hjälper det inte: kontrollera '
                    'planen i Chrome-fönstret (alla rader utfällda?) innan du '
                    'använder den.'
                )
            diff_msg = ''
            if self._matching_tab is not None and parsed is not None:
                try:
                    from fetch_compare import compare_fetches
                    diffs = compare_fetches(self._matching_tab.parsed, parsed)
                except Exception:
                    diffs = []
                if diffs:
                    when = self._matching_tab.fetched_at
                    head = (
                        f"⚠ Ändringar jämfört med planen i fliken"
                        + (f" (hämtad {when})" if when else '') + ":"
                    )
                    diff_msg = head + '\n' + '\n'.join(f'  • {d}' for d in diffs) + '\n\n'
            self._set_instructions(
                f"{summary}\n\n{diff_msg}{action_msg}", warning=warning,
            )
            self.action_btn.pack_forget()
            self.confirm_new_btn.pack_forget()
            self.confirm_replace_btn.pack_forget()
            self.confirm_keep_btn.pack_forget()
            if self._matching_tab is not None:
                self.confirm_replace_btn.config(text='Använd → Ersätt befintlig')
                self.confirm_replace_btn.pack(side='left')
                self.confirm_keep_btn.pack(side='left', padx=(6, 0))
            elif self._empty_tab_to_reuse is not None:
                self.confirm_replace_btn.config(text='Använd → Lägg till i tom flik')
                self.confirm_replace_btn.pack(side='left')
            else:
                self.confirm_new_btn.config(text='Använd → Ny flik')
                self.confirm_new_btn.pack(side='left')
            if problems:
                self.action_btn.config(text='Hämta igen', state='normal')
                self.action_btn.pack(side='left', padx=(6, 0))
            self.status_label.config(text='')

    def _on_action(self):
        if self.state == 'start_chrome':
            self._start_chrome()
        elif self.state == 'wait_login':
            self._check_login_done()
        elif self.state == 'plan_selection':
            self._select_and_fetch()
        elif self.state == 'fetch':
            self._fetch_data()
        elif self.state == 'confirm':
            self._retry_fetch()

    def _retry_fetch(self):
        """Hämta samma plan igen (efter en ofullständig hämtning)."""
        self.fetched_text = ''
        if self._last_plan_url:
            # Planen valdes i listan — öppna den på nytt i en ny flik
            self.state = 'plan_selection'
            self._update_state()
            self._open_plan_and_fetch(self._last_plan_url)
        else:
            # Användaren öppnade planen själv — den är kvar i fliken
            self.state = 'fetch'
            self._update_state()
            self.top.after(50, self._fetch_data)

    # ---- Steg-handlers ----

    def _start_chrome(self):
        chrome_path = find_chrome_path()
        if not chrome_path:
            _show_error_copyable(self.top, "Chrome saknas", "Kunde inte hitta chrome.exe på standardplatserna.\n\n"
                "Installera Chrome eller använd den manuella paste-funktionen istället.")
            return
        if is_port_open(REMOTE_DEBUG_PORT):
            # Befintlig session — hoppa direkt vidare istället för att starta en ny
            self._reusing_session = True
            self.state = 'wait_login'
            self._update_state()
            return
        profile_dir = os.path.join(_app_dir(), '.chrome_minpension')
        os.makedirs(profile_dir, exist_ok=True)
        args = [
            chrome_path,
            f'--remote-debugging-port={REMOTE_DEBUG_PORT}',
            f'--user-data-dir={profile_dir}',
            '--new-window',
            'https://mina-sidor.minpension.se/planera/dina-planer',
        ]
        try:
            self.chrome_proc = subprocess.Popen(args)
        except OSError as e:
            _show_error_copyable(self.top, "Kunde inte starta Chrome", f"Fel: {e}")
            return
        self.state = 'wait_login'
        self._update_state()

    def _check_login_done(self):
        # Verifiera att Chrome fortfarande lyssnar på debug-porten
        if not is_port_open(REMOTE_DEBUG_PORT):
            _show_error_copyable(self.top, "Chrome svarar inte", f"Hittar inte Chrome på port {REMOTE_DEBUG_PORT}. "
                "Är fönstret stängt? Starta om wizarden.")
            return
        # Detektera vilken sidtyp Chrome-fliken visar
        self._last_plan_url = None
        self.action_btn.config(state='disabled')
        self.status_label.config(text='Detekterar sidtyp…')
        self.top.update_idletasks()
        # Anslut på nytt varje gång användaren säger att hen är klar — då
        # väljs den flik som visar minpension.se just nu.
        self._drop_driver()
        driver = self._get_driver()
        if driver is None:
            self.action_btn.config(state='normal')
            return
        try:
            page_info = driver.execute(r"""
                // Plan-sida: har Fäll-ut/Fäll-ihop-knappar
                const btns = document.querySelectorAll(
                    'button.table-cell__button[aria-label]'
                );
                for (const b of btns) {
                    const l = b.getAttribute('aria-label') || '';
                    if (l.includes('Fäll')) {
                        return {type: 'plan'};
                    }
                }
                // Lista-sida: leta efter 'up-plan-card > a.plan-card' (den
                // YTTRE länken per kort — inte de inre knapparna Ändra/Kopiera).
                const cards = document.querySelectorAll('up-plan-card a.plan-card');
                if (cards.length > 0) {
                    const plans = Array.from(cards).map(a => {
                        // Plan-namn: <h3> inuti
                        const h3 = a.querySelector('h3');
                        const name = h3 ? h3.textContent.trim() : '';
                        // Uttagsstart: hitta <dt>Uttagsstart</dt> följt av <dd>
                        let start = '';
                        const dts = a.querySelectorAll('dt');
                        for (const dt of dts) {
                            if (dt.textContent.trim() === 'Uttagsstart') {
                                const dd = dt.nextElementSibling;
                                if (dd && dd.tagName === 'DD') {
                                    start = dd.textContent.trim();
                                }
                                break;
                            }
                        }
                        const display = start
                            ? `${name}  —  Start: ${start}`
                            : name;
                        return { name: display, url: a.getAttribute('href') };
                    });
                    return {type: 'list', plans: plans};
                }
                return {type: 'unknown'};
            """)
        except Exception as e:
            self.action_btn.config(state='normal')
            _show_error_copyable(self.top, "Kunde inte detektera sidan", f"Chrome-fel: {e}")
            return

        page_type = (page_info or {}).get('type', 'unknown')
        self.action_btn.config(state='normal')

        if page_type == 'plan':
            self.state = 'fetch'
            self._update_state()
            self.top.after(50, self._fetch_data)
        elif page_type == 'list':
            self._plan_list = page_info.get('plans') or []
            self.state = 'plan_selection'
            self._update_state()
        else:
            # Varken plan-sida eller lista — felmeddelande som tidigare
            self._no_plan_error = True
            self._update_state()

    def _get_driver(self):
        """Hämta cachad CDP-anslutning eller anslut till rätt Chrome-flik.

        Om en scrape-flik är öppen ansluts den, annars den flik som visar
        minpension.se (eller första fliken).
        """
        if self._driver is not None:
            # Verifiera att anslutningen fortfarande lever
            try:
                self._driver.current_url()
                return self._driver
            except (CdpError, OSError):
                self._drop_driver()
        try:
            if self._scrape_tab_handle:
                target = next(
                    (p for p in list_pages(REMOTE_DEBUG_PORT)
                     if p['id'] == self._scrape_tab_handle),
                    None,
                )
                if target is None:
                    raise CdpError('Den öppnade plan-fliken finns inte längre')
                self._driver = CdpPage(target)
            else:
                self._driver = connect_best_page(REMOTE_DEBUG_PORT)
        except (CdpError, OSError) as e:
            _show_error_copyable(self.top, "Kunde inte ansluta till Chrome", f"Chrome-fel: {e}")
            return None
        return self._driver

    def _drop_driver(self):
        """Stäng cachad CDP-anslutning (Chrome och fliken lämnas orörda)."""
        driver = self._driver
        self._driver = None
        if driver is not None:
            try:
                driver.close()
            except Exception:
                pass

    def _populate_plan_listbox(self):
        """Fyll listboxen med (eventuellt filtrerade) planer från self._plan_list.

        Förväljer raden som matchar nuvarande aktiva flikens plan-namn — om
        ingen filter är satt och planen finns i listan. Returnerar True om
        sådan aktiv-plan-matchning hittades (så att caller kan fokusera
        listboxen istället för sökfältet)."""
        pattern = (self.plan_filter_var.get() or '').lower().strip()
        self.plan_listbox.delete(0, 'end')
        self._filtered_indices = []
        for i, p in enumerate(self._plan_list or []):
            name = p.get('name', '')
            if not pattern or pattern in name.lower():
                self.plan_listbox.insert('end', name)
                self._filtered_indices.append(i)
        # Standardval: första raden. Om ingen filter är satt och aktiv flik
        # har en plan som finns i listan — välj den istället.
        preselect_idx = 0
        matched_active = False
        if not pattern:
            active = self.app._current_tab()
            active_name = ''
            if active and active.parsed and active.parsed.plan_name:
                active_name = active.parsed.plan_name
            if active_name:
                for li, fi in enumerate(self._filtered_indices):
                    p = (self._plan_list or [])[fi]
                    raw = p.get('name', '').split('  —  ')[0].strip()
                    if raw == active_name:
                        preselect_idx = li
                        matched_active = True
                        break
        if self.plan_listbox.size() > 0:
            self.plan_listbox.selection_clear(0, 'end')
            self.plan_listbox.selection_set(preselect_idx)
            self.plan_listbox.activate(preselect_idx)
            self.plan_listbox.see(preselect_idx)
        return matched_active

    def _on_plan_filter_change(self, *_):
        self._populate_plan_listbox()

    def _focus_listbox_top(self):
        self.plan_listbox.focus_set()
        if self.plan_listbox.size() > 0:
            self.plan_listbox.selection_clear(0, 'end')
            self.plan_listbox.selection_set(0)
            self.plan_listbox.activate(0)

    def _select_and_fetch(self):
        """Öppna vald plan i en NY Chrome-flik (så plan-listan finns kvar i
        original-fliken), vänta på att den laddas, och fortsätt med fetch.
        Nya fliken stängs efter hämtning så användaren är tillbaka i listan."""
        sel = self.plan_listbox.curselection()
        if not sel or not self._plan_list:
            messagebox.showinfo(
                "Ingen plan vald", "Välj en plan i listan först.",
                parent=self.top,
            )
            return
        listbox_idx = sel[0]
        if listbox_idx >= len(self._filtered_indices):
            _show_error_copyable(self.top, "Fel", "Ogiltigt val.")
            return
        idx = self._filtered_indices[listbox_idx]
        if idx >= len(self._plan_list):
            _show_error_copyable(self.top, "Fel", "Ogiltigt val.")
            return
        plan_url = self._plan_list[idx].get('url', '')
        self._open_plan_and_fetch(plan_url)

    def _open_plan_and_fetch(self, plan_url: str):
        """Öppna plan-listan i en ny flik, klicka planen med plan_url och
        hämta den. Används vid val i listan och av "Hämta igen"."""
        self._last_plan_url = plan_url
        driver = self._get_driver()
        if driver is None:
            return
        self.action_btn.config(state='disabled')
        self.status_label.config(text='Öppnar ny Chrome-flik…')
        self.top.config(cursor='watch')
        self.top.update_idletasks()
        try:
            # Spara nuvarande flikens id (plan-listan)
            self._list_tab_handle = driver.target_id
            # Öppna ny flik med plan-LISTAN på den inloggade subdomänen
            # `mina-sidor.minpension.se` (`www.minpension.se` är den publika
            # marknadssajten och har inte /planera/-rutterna). Vi navigerar
            # till listan istället för direkt till en plan eftersom
            # Angular-SPA:n inte serverar deep links statiskt.
            target = new_page(
                REMOTE_DEBUG_PORT,
                'https://mina-sidor.minpension.se/planera/dina-planer',
            )
            self._drop_driver()
            self._scrape_tab_handle = target['id']
            self._driver = CdpPage(target)
        except (CdpError, OSError) as e:
            self.top.config(cursor='')
            self.action_btn.config(state='normal')
            _show_error_copyable(
                self.top, "Kunde inte öppna plan", f"Chrome-fel: {e}",
            )
            self._close_scrape_tab()
            return
        # Vänta på att plan-listan laddas i nya fliken, sen klicka rätt plan
        self.status_label.config(
            text='Väntar på plan-listan i nya fliken…',
        )
        self.top.update_idletasks()
        self._wait_for_list_and_click(plan_url=plan_url, attempts=30)

    def _wait_for_list_and_click(self, plan_url: str, attempts: int):
        """Poll tills plan-listan är laddad i nya fliken, klicka sen rätt plan.

        Matchar via href för säkrast resultat (om ordning ändras matchar vi
        ändå rätt plan). Fortsätter sen till _wait_for_plan_load.
        """
        if attempts <= 0:
            self.top.config(cursor='')
            self.action_btn.config(state='normal')
            _show_error_copyable(
                self.top, "Tidsgräns",
                "Plan-listan laddades inte i nya fliken i tid.",
            )
            self._close_scrape_tab()
            return
        # Hitta rätt kort genom att matcha href och märk det för klick
        driver = None
        found = False
        try:
            driver = self._driver
            if driver is not None:
                found = bool(driver.execute(f"""
                    const want = {json.dumps(plan_url or '')};
                    if (!want) return false;
                    const cards = document.querySelectorAll('up-plan-card a.plan-card');
                    for (const a of cards) {{
                        if ((a.getAttribute('href') || '').endsWith(want)
                                || (a.href || '').endsWith(want)) {{
                            a.setAttribute('data-pp-target', '1');
                            return true;
                        }}
                    }}
                    return false;
                """))
        except (CdpError, OSError):
            found = False
        if found:
            try:
                method = driver.click_selector('[data-pp-target="1"]')
                # Ett riktigt musklick kan träffa ett overlay/banner — kontrollera
                # strax att sidan börjat byta; annars JS-click som reserv.
                import time
                time.sleep(0.4)
                still_list = driver.execute(
                    "return !!document.querySelector('[data-pp-target=\"1\"]');"
                )
                if method == 'mouse' and still_list:
                    driver.execute(
                        "const a = document.querySelector('[data-pp-target=\"1\"]');"
                        " if (a) a.click(); return true;"
                    )
            except (CdpError, OSError) as e:
                self.top.config(cursor='')
                self.action_btn.config(state='normal')
                _show_error_copyable(
                    self.top, "Kunde inte klicka plan", f"Chrome-fel: {e}",
                )
                self._close_scrape_tab()
                return
            self.status_label.config(text='Väntar på att plan-sidan laddas…')
            self.top.update_idletasks()
            self._wait_for_plan_load(attempts=30)
            return
        # Inte hittad än — försök igen
        self.top.after(
            500, lambda: self._wait_for_list_and_click(plan_url, attempts - 1),
        )

    def _wait_for_plan_load(self, attempts: int):
        """Poll tills plan-sidans Fäll-ut-knappar dyker upp (eller timeout)."""
        if attempts <= 0:
            self.top.config(cursor='')
            self.action_btn.config(state='normal')
            _show_error_copyable(
                self.top, "Tidsgräns",
                "Plan-sidan laddades inte i tid. Försök igen eller "
                "navigera manuellt till planen.",
            )
            return
        try:
            # Använd befintlig anslutning (scrape-fliken) — _get_driver skulle
            # visa en feldialog vid varje misslyckat poll-försök.
            driver = self._driver
            has_plan = driver.execute(r"""
                const btns = document.querySelectorAll(
                    'button.table-cell__button[aria-label]'
                );
                for (const b of btns) {
                    const l = b.getAttribute('aria-label') || '';
                    if (l.includes('Fäll')) return true;
                }
                return false;
            """) if driver else False
        except Exception:
            has_plan = False
        if has_plan:
            self.top.config(cursor='')
            self.state = 'fetch'
            self._update_state()
            self.top.after(50, self._fetch_data)
            return
        self.top.after(500, lambda: self._wait_for_plan_load(attempts - 1))

    def _fetch_data(self):
        self.action_btn.config(state='disabled')
        self.top.config(cursor='watch')
        first_connect = self._driver is None
        self.status_label.config(
            text='Ansluter till Chrome…' if first_connect else 'Använder befintlig anslutning…',
        )
        self.top.update_idletasks()
        driver = self._get_driver()
        if driver is None:
            self.top.config(cursor='')
            self.action_btn.config(state='normal')
            return
        n_expanded = 0
        try:
            # Verifiera först att en plan är öppen — prognos-tabellen har
            # antingen "Fäll ut" eller "Fäll ihop"-knappar.
            self.status_label.config(text='Kontrollerar att en plan är öppen…')
            self.top.update_idletasks()
            has_plan = driver.execute(r"""
                const btns = document.querySelectorAll(
                    'button.table-cell__button[aria-label]'
                );
                for (const b of btns) {
                    const l = b.getAttribute('aria-label') || '';
                    if (l.includes('Fäll ut') || l.includes('Fäll ihop')) {
                        return true;
                    }
                }
                return false;
            """)
            if not has_plan:
                self.top.config(cursor='')
                self.action_btn.config(state='normal')
                self._no_plan_error = True
                self.state = 'wait_login'
                self._update_state()
                return

            # Se till att "Visa detaljer och ändra per pension"-checkboxen är
            # ikryssad — annars är expand-knapparna inte renderade i DOM:en och
            # _expand_all_details hittar inget att klicka på.
            self.status_label.config(text='Kontrollerar detalj-checkboxen…')
            self.top.update_idletasks()
            checkbox_status = driver.execute(r"""
                const label = 'Visa detaljer och ändra per pension';
                const walker = document.createTreeWalker(
                    document.body, NodeFilter.SHOW_TEXT, null, false
                );
                let node;
                while (node = walker.nextNode()) {
                    const t = (node.nodeValue || '').trim();
                    if (!t.includes(label)) continue;
                    // Hitta närmaste förälder som innehåller en checkbox
                    let el = node.parentElement;
                    for (let i = 0; i < 8 && el; i++) {
                        const cb = el.querySelector('input[type="checkbox"]');
                        if (cb) {
                            if (!cb.checked) {
                                // Klicka på associerad label om möjligt
                                // (Angular/Material lyssnar ofta på label-klick).
                                const lbl = cb.id
                                    ? document.querySelector('label[for="' + cb.id + '"]')
                                    : cb.closest('label');
                                if (lbl) { lbl.click(); } else { cb.click(); }
                                return 'checked';
                            }
                            return 'already-checked';
                        }
                        el = el.parentElement;
                    }
                }
                return 'not-found';
            """)
            if checkbox_status == 'checked':
                # Ge Angular tid att rendera de nyexponerade rad-elementen
                import time
                time.sleep(0.6)

            self.status_label.config(text='Expanderar försäkrings-detaljer…')
            self.top.update_idletasks()
            n_expanded, expand_log = _expand_all_details(driver)
            self._expand_log = expand_log
            # Liten paus så att de utfällda sektionerna får tid att animera in
            import time
            time.sleep(0.4)
            self.status_label.config(text='Läser sidans text…')
            self.top.update_idletasks()
            # Selection.toString() mimar exakt vad Ctrl+A+Ctrl+C ger —
            # inklusive tab-tecken mellan tabellceller. Detta är vad
            # parsing.py förväntar sig (innerText producerar inga tabs).
            text = driver.execute(r"""
                const sel = window.getSelection();
                sel.removeAllRanges();
                const range = document.createRange();
                range.selectNodeContents(document.body);
                sel.addRange(range);
                const t = sel.toString();
                sel.removeAllRanges();
                return t;
            """) or ''
            # Försäkringsnummer syns inte som text, men varje försäkringsrad i
            # prognostabellen har data-testid="planera-forsakring-<nummer>"
            # (finns när kategorierna är utfällda). Läggs som ett block sist
            # i texten — se parsing.format_policy_block.
            policy_pairs = driver.execute(r"""
                const pre = 'planera-forsakring-';
                return Array.from(document.querySelectorAll(
                    'app-prognos-table-row[data-testid^="' + pre + '"]'
                )).map(r => {
                    const lbl = r.querySelector('app-prognos-table-row-label');
                    const name = lbl
                        ? (lbl.getAttribute('title') || lbl.textContent).replace(/\s+/g, ' ').trim()
                        : '';
                    return [name, r.getAttribute('data-testid').slice(pre.length)];
                }).filter(p => p[0] && p[1]);
            """) or []
            self._policy_count = len(policy_pairs)
            if text and policy_pairs:
                from parsing import format_policy_block
                text = text.rstrip('\n') + format_policy_block(policy_pairs)
        except Exception as e:
            # Driver kan ha tappat anslutning — släpp cachen så nästa försök
            # gör en ny anslutning
            self._drop_driver()
            self.top.config(cursor='')
            # Re-packa action-knappen (gömdes i fetch-state) så användaren
            # kan trigga retry
            self.action_btn.pack(side='left')
            self.action_btn.config(state='normal', text='Försök igen')
            _show_error_copyable(self.top, "Kunde inte hämta data", f"Chrome-fel: {e}")
            self._close_scrape_tab()
            return
        self.top.config(cursor='')
        self.fetched_text = text or ''
        self._expanded_count = n_expanded
        if not self.fetched_text.strip():
            self.action_btn.config(state='normal')
            messagebox.showwarning(
                "Tom sida",
                "Hämtade text var tom — kontrollera att du är på en plan-sida.",
                parent=self.top,
            )
            self._close_scrape_tab()
            return
        # Stäng den extra Chrome-fliken om vi öppnade en, så användaren är
        # tillbaka på plan-listan inför ev. nästa hämtning
        self._close_scrape_tab()
        self.state = 'confirm'
        self._update_state()

    def _close_scrape_tab(self):
        """Stäng den nya Chrome-fliken (om öppnad) och växla tillbaka till listan."""
        if not self._scrape_tab_handle:
            return
        scrape_id = self._scrape_tab_handle
        self._scrape_tab_handle = None
        # Anslutningen gäller scrape-fliken — släpp den; nästa _get_driver
        # ansluter till listfliken igen.
        if self._driver is not None and self._driver.target_id == scrape_id:
            self._drop_driver()
        try:
            close_page(REMOTE_DEBUG_PORT, scrape_id)
        except CdpError:
            pass
        if self._list_tab_handle:
            try:
                activate_page(REMOTE_DEBUG_PORT, self._list_tab_handle)
            except CdpError:
                pass

    @staticmethod
    def _extract_plan_name(text: str) -> str:
        """Försök läsa ut plan-namnet via befintliga parsern; fall tillbaka på '<okänt>'."""
        try:
            from parsing import parse_minpension_text
            parsed = parse_minpension_text(text)
            return parsed.plan_name or '<okänt>'
        except Exception:
            return '<okänt>'

    @staticmethod
    def _format_plan_summary(parsed, n_chars: int, n_expanded: int) -> str:
        """Bygg en mer informativ sammanfattning av hämtad plan för confirm-vyn."""
        header = (
            f"Hämtade {n_chars} tecken från Chrome-fliken "
            f"(klickade {n_expanded} expanderingar totalt)."
        )
        if parsed is None or not parsed.plan_name:
            return f"{header}\n\nKunde inte tolka planen — verifiera manuellt."

        def fmt_ym(ym):
            if not ym:
                return '—'
            return f"{ym[0]}-{ym[1]:02d}"

        def fmt_duration(dur):
            if dur is None:
                return 'Livet ut'
            y, m = dur
            if y and m:
                return f"{y} år {m} mån"
            if y:
                return f"{y} år"
            if m:
                return f"{m} mån"
            return '—'

        lines = [header, '', f"Plan: {parsed.plan_name}"]

        if parsed.breakpoints:
            first = parsed.breakpoints[0].date
            last = parsed.breakpoints[-1].date
            lines.append(
                f"Brytpunkter: {len(parsed.breakpoints)} "
                f"({fmt_ym(first)} → {fmt_ym(last)})"
            )

        if parsed.insurances:
            n_total = len(parsed.insurances)
            n_with = sum(
                1 for ins in parsed.insurances if ins.amounts_before_tax
            )
            if n_with == 0:
                lines.append("Inkomst per försäkring: saknas")
            elif n_with == n_total:
                lines.append(
                    f"Inkomst per försäkring: inläst ({n_with}/{n_total})"
                )
            else:
                lines.append(
                    f"Inkomst per försäkring: delvis ({n_with}/{n_total})"
                )

            n_ids = sum(1 for ins in parsed.insurances if ins.policy_id)
            lines.append(
                f"Försäkringsnummer: inlästa ({n_ids}/{n_total})" if n_ids
                else "Försäkringsnummer: saknas"
            )

            lines.append('')
            lines.append(f"Försäkringar ({n_total}):")
            from parsing import display_name
            name_w = min(
                max((len(display_name(ins)) for ins in parsed.insurances), default=20),
                48,
            )
            for ins in parsed.insurances:
                nm = display_name(ins)
                if len(nm) > name_w:
                    nm = nm[: name_w - 1] + '…'
                start_s = fmt_ym(ins.start)
                dur_s = fmt_duration(ins.duration)
                lines.append(f"  • {nm:<{name_w}}  {start_s}  {dur_s}")

        return '\n'.join(lines)

    def _apply_to_tab(self, new: bool, keep_old: bool = False):
        text = self.fetched_text
        if not text:
            return
        matching = getattr(self, '_matching_tab', None)
        if keep_old and matching is not None and matching in self.app.tabs:
            # Behåll den gamla planen under nytt namn och lägg den nya i en
            # egen flik på den gamlas plats (den gamla hamnar direkt efter)
            position = self.app.tabs.index(matching)
            self.app.rename_plan_as_old(matching)
            tab = self.app.add_tab(select=True)
            self.app.move_tab(tab, position)
        elif new:
            tab = self.app.add_tab(select=True)
        else:
            # Prioritetsordning för ej-ny: matchande plan-flik → tom flik
            # (inga planer inlästa) → aktiv flik (defensiv backup)
            tab = (
                getattr(self, '_matching_tab', None)
                or getattr(self, '_empty_tab_to_reuse', None)
                or self.app._current_tab()
            )
            if tab is None:
                tab = self.app.add_tab(select=True)
        # Rensa paste-rutan (inklusive placeholder) och klistra in
        tab._clear_paste_placeholder()
        tab.paste_text.delete('1.0', 'end')
        tab.paste_text.insert('1.0', text)
        tab.on_parse()
        # Stämpla när hämtningen gjordes (lokal tid, ISO-format med minuter)
        from datetime import datetime
        tab.fetched_at = datetime.now().strftime('%Y-%m-%d %H:%M')
        try:
            self.app._update_active_plan_label()
        except (AttributeError, tk.TclError):
            pass
        # Växla till den påverkade fliken så användaren ser resultatet direkt
        try:
            self.app.notebook.select(tab.frame)
        except tk.TclError:
            pass
        self._on_close()

    def _on_close(self):
        # Spara fönstrets aktuella position/storlek så det öppnas på samma
        # plats nästa gång
        try:
            self.app._minpension_wizard_geometry = self.top.geometry()
        except tk.TclError:
            pass
        # Stäng ev. öppen scrape-flik och släpp CDP-anslutningen
        # (Chrome själv förblir öppen så att sessionen kan återanvändas).
        self._close_scrape_tab()
        self._drop_driver()
        try:
            self.top.destroy()
        except tk.TclError:
            pass
        self.app._minpension_wizard = None
