# CLAUDE.md

Pensionsplanerare (`pension_planner`) är en tkinter-app i Python som läser in
uttagsplaner från minpension.se, räknar fram hur sparandet utvecklas över tid
och hjälper användaren jämföra och föreslå bättre uttagsstrategier.
Användardokumentation finns i `README.md`; beräkningsmodellen (Kvar #1/#2/#3,
tillväxt, skatt, approximation för ändrade försäkringar) i `BERAKNINGAR.md`.

## Språk och konventioner

- Allt är på svenska: UI-texter, kommentarer, docstrings, README och
  commit-meddelanden. Fortsätt så.
- Commit-meddelanden: en kort rad i imperativ/beskrivande form, ev. med
  prefix för område, t.ex. `Parser: …`, `README: …`, `Hämta plan: …`.
- Uppdatera `README.md` (och `BERAKNINGAR.md` om beräkningar ändras) när
  användarsynligt beteende ändras.
- Python ≥ 3.9 ska fortsätta fungera (se `requirements.txt`); utvecklas
  för närvarande på Python 3.14 under Windows.

## Köra

```
python -m pip install -r requirements.txt   # eller install.bat
python pension_planner.py                    # eller start.bat (pythonw, ingen konsol)
```

Inga beroenden utöver `requirements.txt` behövs för "Hämta från minpension.se".
Start loggas till `pension_planner_startup.log`, krascher till
`pension_planner_error.log`.

## Testa

```
python -m unittest -v           # automatiska tester i tests/ (bara standardbiblioteket)
python test_scenarios.py        # bygger ParsedPlan direkt och kör calculate_plan
python generate_test_plans.py   # skapar test_plans.json att öppna via Arkiv → Öppna
```

- `tests/` använder `unittest` (inget pytest). `tests/fixtures.py` bygger
  påhittad minpension-text i samma format som en riktig hämtning — använd
  den i nya tester, aldrig riktiga data eller försäkringsnummer.
- `tests/test_calculations.py` har `SNAPSHOT` med slutvärden för alla
  scenarier i `test_scenarios.py`. Ändras beräkningarna med flit: uppdatera
  SNAPSHOT (kommandot står i testet) och `BERAKNINGAR.md`.
- GitHub Actions (`.github/workflows/tester.yml`) kör testerna vid varje
  push: Windows med Python 3.9 och 3.14 samt Linux.
- GUI-ändringar behöver fortfarande provas genom att starta appen.

## Struktur

- `pension_planner.py` — startpunkten: huvudfönstret `PensionPlannerApp`
  (menyer, flikar, inställningar, spara/öppna), `main`, start-/kraschloggning
  och versionshantering (`get_app_version`, VERSION_*/FALLBACK_*).
- `calc.py` — beräkningskärnan utan GUI: `calculate_plan`, `cost`, skatt per
  ålder, approximation för ändrade försäkringar (`_monthly_from_new_config`),
  belopp per försäkring, `_parsed_plan_to_dict`/`_dict_to_parsed_plan`,
  `fmt_kr`. `END_AGE` ("Räkna till ålder") är ett modulvärde som appen sätter
  — läs och skriv det som `calc.END_AGE`, importera det aldrig med
  `from calc import END_AGE` (då syns inte ändringar).
- `optimizer.py` — optimeraren (`optimize_plan_greedy`, `_score_plan`,
  `_synth_optimized_plan`).
- `pdf_export.py` — `export_to_pdf` (reportlab).
- `backup.py` — sparande med säkerhetskopia: förra versionen kopieras till
  `Säkerhetskopior/` bredvid filen (20 senaste per fil), sedan skrivs filen
  via temporär fil + `os.replace` (`save_with_backup`). Mappen är
  gitignorerad — kopiorna innehåller riktiga pensionsdata.
- `app_common.py` — konstanter (KVAR_LABELS, färger, DEFAULT_BRACKETS …) och
  `STATE_FILE`; använd `app_common.STATE_FILE` så att tester kan peka om den.
- `ui_common.py` — GUI-hjälpare: dialogplacering/skärmar, `_Tooltip`,
  färgprickar, scrollbars, öppna fil med standardprogram.
- `plan_tab.py` (`PlanTab`, en flik per plan), `compare_window.py`
  (`CompareWindow`, Jämför planer), `suggest_window.py`
  (`SuggestPlanWindow`, Planera uttag).
- Beroenden går bara nedåt: fönstermodulerna importerar calc/ui_common/
  app_common, aldrig `pension_planner` (som körs som `__main__` och då
  skulle laddas en gång till).
- `parsing.py` — parser för text från minpension.se: `Insurance`,
  `Breakpoint`, `ParsedPlan`, `parse_minpension_text`.
- `minpension_wizard.py` — guidad hämtning: startar Chrome med
  remote-debugging (port 9222, profil i `.chrome_minpension/`), användaren
  loggar in själv, sedan läses sidans text via `cdp_client.py`.
- `cdp_client.py` — minimal Chrome DevTools Protocol-klient (HTTP +
  WebSocket, bara standardbiblioteket). Ersätter Selenium, vars
  `selenium-manager.exe`/chromedriver blockeras av Windows Smart App
  Control. Lägg inte tillbaka beroenden som kräver extra `.exe`-filer.
- Försäkringsnummer: wizarden läser `data-testid="planera-forsakring-<nr>"`
  och lägger dem i ett block sist i hämtad text (`parsing.format_policy_block`
  / `split_policy_block`) → `Insurance.policy_id`. Visa bara
  `policy_short`/`display_name` (fyra sista tecknen) — numren kan innehålla
  personnummer; aldrig i PDF, testdata eller commits.
- `fetch_compare.py` — `fetch_problems` kontrollerar att en hämtning är
  komplett (belopp per försäkring + lön = minpensions "Summa före skatt";
  lönen finns i `ParsedPlan.category_totals['lön']`), `compare_fetches`
  jämför ny hämtning med befintlig flik (på försäkringsnummer, annars namn).
  Båda visas i wizardens bekräftelsesteg; vid problem finns "Hämta igen".
- `plan_analysis.py` — ren beräkning för Jämför-fliken "Brytpunkt & vård":
  `crossovers` (när en plans Kvar går om en annans) och `care_buffer`
  (största extra kr/mån från en ålder utan att Kvar blir negativt).
- `expense_window.py` — utgiftsdetaljer (kategorier × 6 åldersspann).
- `insurance_income_window.py` — kr/mån före skatt per försäkring.
- `monthly_detail_window.py` — månadsvis detalj för aktiv flik.
- `plan_to_excel.py`, `table_to_excel*.py` — äldre fristående verktyg
  (urklipp → TSV för Excel).
- `scripts/generate_demo.py` + `templates/demo_settings.json` — genererar
  `Saved/demo_planer.json` (fabricerade siffror, deterministisk). Filen är
  incheckad så att den finns direkt efter nedladdning; generera om och checka
  in den om mallen ändras. Övriga filer i `Saved/` ignoreras av git.

## Bygga och versioner

- Version = `v{VERSION_MAJOR}.<antal commits + VERSION_COUNT_OFFSET>.0`,
  konstanterna finns i `pension_planner.py`. Vid .py-körning frågas git.
  Utan git (källkod nedladdad som zip från GitHub) visas commit-id/datum från
  `archive_version.py`, som git fyller i via `export-subst` (`.gitattributes`).
  Versionsnumret räknas där fram ur `%(describe)` (närmaste tagg + antal
  commits sedan den) — därför måste release-taggar `vX.N.0` sättas på den
  commit där versionen är vX.N.0 (den commit `bump_version.py` byggdes från).
- Före exe-bygge: `python bump_version.py` (uppdaterar FALLBACK_*-värdena).
- `python build.py` — genererar demo, kör PyInstaller (`build.spec`,
  onedir) och skapar `dist/pensionsplanerare.zip` för GitHub Release.

## Viktigt

- Repot är publikt (GitHub `maxruben/pensionsplanerare`). Riktiga
  pensionsdata får aldrig committas: sparade inställningar/planer
  (`*_settings.json`, `*_planer.json`, `.pension_planner_state.json`),
  `Saved/*.json`, `.chrome_minpension/` och loggar är gitignorerade —
  håll det så. Testdata och demo ska vara fabricerade.
- Beräkningarna är en empiriskt kalibrerad approximation, inte minpensions
  aktuariella modell; ändra dem varsamt och kör testerna.
