"""Automatiska säkerhetskopior och säker skrivning av sparade filer.

När en fil sparas över kopieras den förra versionen först till mappen
"Säkerhetskopior" bredvid filen, med datum och tid i namnet:

    Saved/2027_planer.json
    Saved/Säkerhetskopior/2027_planer_2026-12-27_153012.json

De KEEP_PER_FILE senaste kopiorna per fil sparas; äldre tas bort. Är filen
oförändrad sedan senaste kopian görs ingen ny.

Själva sparandet skrivs först till en temporär fil som sedan byter plats
med den riktiga (atomic_write_json). Kraschar programmet eller tar disken
slut mitt i skrivningen finns den gamla filen kvar orörd.

Ren filhantering utan GUI, så att den kan testas separat.
"""

import json
import os
import re
from datetime import datetime

BACKUP_DIR_NAME = 'Säkerhetskopior'
KEEP_PER_FILE = 20

# namn_ÅÅÅÅ-MM-DD_HHMMSS[-N].ext — "-N" om flera kopior görs samma sekund
_STAMP_RE = re.compile(
    r'^(?P<stem>.+)_(?P<stamp>\d{4}-\d{2}-\d{2}_\d{6})(?:-(?P<n>\d+))?(?P<ext>\.[^.]+)$'
)
_STAMP_FMT = '%Y-%m-%d_%H%M%S'


def backup_dir_for(path: str) -> str:
    """Mappen där säkerhetskopior av `path` läggs."""
    return os.path.join(os.path.dirname(os.path.abspath(path)), BACKUP_DIR_NAME)


def list_backups(path: str) -> list:
    """Säkerhetskopior av `path`, nyast först: [(datetime, sökväg), …]."""
    folder = backup_dir_for(path)
    stem, ext = os.path.splitext(os.path.basename(path))
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    for name in names:
        m = _STAMP_RE.match(name)
        if not m or m.group('stem') != stem or m.group('ext').lower() != ext.lower():
            continue
        try:
            when = datetime.strptime(m.group('stamp'), _STAMP_FMT)
        except ValueError:
            continue
        out.append((when, int(m.group('n') or 1), os.path.join(folder, name)))
    out.sort(reverse=True)
    return [(when, p) for when, _, p in out]


def _read_bytes(path: str):
    try:
        with open(path, 'rb') as f:
            return f.read()
    except OSError:
        return None


def make_backup(path: str, keep: int = KEEP_PER_FILE, now: datetime = None):
    """Kopiera nuvarande `path` till säkerhetskopiemappen innan den skrivs
    över. Returnerar sökvägen till kopian, eller None om ingen behövdes
    (filen finns inte, är tom eller är identisk med senaste kopian)."""
    current = _read_bytes(path)
    if not current:
        return None
    existing = list_backups(path)
    if existing and _read_bytes(existing[0][1]) == current:
        return None
    folder = backup_dir_for(path)
    os.makedirs(folder, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(path))
    when = now or datetime.now()
    target = os.path.join(folder, f'{stem}_{when.strftime(_STAMP_FMT)}{ext}')
    n = 1
    while os.path.exists(target):  # två sparningar samma sekund
        n += 1
        target = os.path.join(folder, f'{stem}_{when.strftime(_STAMP_FMT)}-{n}{ext}')
    with open(target, 'wb') as f:
        f.write(current)
    prune_backups(path, keep)
    return target


def prune_backups(path: str, keep: int = KEEP_PER_FILE) -> list:
    """Ta bort alla utom de `keep` senaste kopiorna. Returnerar borttagna."""
    removed = []
    for _, old in list_backups(path)[keep:]:
        try:
            os.remove(old)
            removed.append(old)
        except OSError:
            pass
    return removed


def original_for_backup(backup_path: str):
    """Om `backup_path` är en säkerhetskopia: sökvägen till originalfilen
    den kopierades från, annars None."""
    folder = os.path.dirname(os.path.abspath(backup_path))
    if os.path.basename(folder) != BACKUP_DIR_NAME:
        return None
    m = _STAMP_RE.match(os.path.basename(backup_path))
    if not m:
        return None
    return os.path.join(os.path.dirname(folder), m.group('stem') + m.group('ext'))


def backup_time(backup_path: str):
    """Tidpunkten i en säkerhetskopias namn (datetime), annars None."""
    m = _STAMP_RE.match(os.path.basename(backup_path))
    if not m:
        return None
    try:
        return datetime.strptime(m.group('stamp'), _STAMP_FMT)
    except ValueError:
        return None


def atomic_write_json(path: str, data) -> None:
    """Skriv `data` som JSON utan risk att förstöra en befintlig fil: först
    till en temporär fil i samma mapp, sedan byter den plats med `path`."""
    tmp = f'{path}.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def save_with_backup(path: str, data, keep: int = KEEP_PER_FILE):
    """Säkerhetskopiera befintlig fil och skriv sedan `data` säkert.
    Returnerar sökvägen till säkerhetskopian (eller None).

    Misslyckas kopieringen sparas filen ändå — säkerhetskopian är en extra
    trygghet och får inte hindra användaren från att spara."""
    try:
        backup = make_backup(path, keep)
    except OSError:
        backup = None
    atomic_write_json(path, data)
    return backup
