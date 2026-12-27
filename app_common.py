"""Gemensamma konstanter och sökvägar för Pensionsplaneraren.

STATE_FILE läses som app_common.STATE_FILE (inte importerad kopia) så att
tester kan peka om den.
"""

import os
import sys


def _app_dir() -> str:
    """Returnerar katalogen där .py- eller .exe-filen ligger."""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


STATE_FILE = os.path.join(_app_dir(), '.pension_planner_state.json')


# Visas i huvudfönstret i stället för plan-flikarna när ingen plan är inläst
NO_PLAN_TEXT = (
    'Ingen plan är inläst.\n\n'
    'Öppna en grupp redan sparade planer med Arkiv → Öppna...\n\n'
    'Alternativt hämtar du planer från minpension.se med\n'
    'Verktyg → Hämta från minpension.se... eller '
    'knappen "Hämta plan" uppe till höger.\n'
    'Du kan också klistra in en kopierad plan med\n'
    'Verktyg → Klistra in kopierad text från minpension.se...'
)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

DEFAULT_BRACKETS = [(63, 24000), (70, 28000), (75, 26000), (80, 23000), (85, 21500), (100, 21500)]
NUM_COST_SETS = 5

# Färger för Kvar-graferna i diagram + tooltip (matplotlib tab10 defaults)
KVAR_COLORS = ['#1f77b4', '#ff7f0e', '#2ca02c']

# Etiketter för de tre Kvar-graferna. Index 0=#1, 1=#2, 2=#3. Speglar
# antagandet om hur mycket av årets överskott som sparas (100% / 0% / 50%).
KVAR_LABELS = ('Spara allt överskott', 'Spara inget', 'Spara hälften av överskottet')

# Hjälp-text som visas i paste-rutan när den är tom
PASTE_PLACEHOLDER = (
    "1. Logga in på minpension.se\n"
    "2. Öppna en uttagsplan\n"
    "3. Markera allt (Ctrl+A) och kopiera (Ctrl+C)\n"
    "4. Klistra in här (Ctrl+V eller höger klick + Klistra in)"
)

# Kolumnbeskrivning — används både i GUI:t och i PDF-exporten
COLUMN_DESCRIPTIONS = [
    ("Diff/mån:", "Efter skatt minus Utgifter (per månad)"),
    ("Diff/år:", "Summa av månadens Diff för året"),
    ("Ack diff #1:", "Bästa fallet: 100% av överskottet sparas"),
    ("Ack diff #2:", "Sämsta fallet: 0% av överskottet sparas"),
    ("Ack diff #3:", "Realistiskt: 50% av överskottet sparas"),
    (f"{KVAR_LABELS[0]}:", "Sparande + Ack diff #1 (bästa fall)"),
    (f"{KVAR_LABELS[1]}:", "Sparande + Ack diff #2 (sämsta fall)"),
    (f"{KVAR_LABELS[2]}:", "Sparande + Ack diff #3 (mellan)"),
]

# Färgpalett för försäkringar (matplotlib tab20 — 20 distinkta färger,
# räcker till de flesta planer utan att färger upprepas)
INSURANCE_COLORS = [
    '#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd',
    '#8c564b', '#e377c2', '#7f7f7f', '#bcbd22', '#17becf',
    '#aec7e8', '#ffbb78', '#98df8a', '#ff9896', '#c5b0d5',
    '#c49c94', '#f7b6d2', '#c7c7c7', '#dbdb8d', '#9edae5',
]


# Färgpalett för olika planer i jämför-fönstret (matplotlib's tableau-färger)
COMPARE_COLORS = [
    '#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd',
    '#8c564b', '#e377c2', '#7f7f7f', '#bcbd22', '#17becf',
]
