"""Versionsinformation för källkod som laddats ner som zip från GitHub.

En zip från GitHub ("Code → Download ZIP") eller `git archive` saknar
git-historik, så versionen kan inte frågas fram ur git. Med `export-subst`
i .gitattributes ersätter git platshållarna nedan med commit-id och datum
när zip-filen skapas. I ett klonat repo står platshållarna kvar orörda —
där används git direkt i stället (se pension_planner.get_app_version).

Versionsnumret (v<major>.<antal commits + förskjutning>.0) kan inte skrivas
in direkt, men ARCHIVE_DESCRIBE får närmaste tagg plus antal commits sedan
den, t.ex. 'v1.8.0-7-g2e78fba' → v1.15.0. Det förutsätter att taggarna
följer samma numrering (taggen vX.N.0 sitter på den commit där
versionen är vX.N.0), vilket bump_version.py/build.py-flödet ger.
"""

import re

ARCHIVE_SHA = '$Format:%h$'
ARCHIVE_DATE = '$Format:%cs$'
ARCHIVE_DESCRIBE = '$Format:%(describe:tags=true,match=v*)$'

_DESCRIBE_RE = re.compile(r'^v(\d+)\.(\d+)\.(\d+)(?:-(\d+)-g[0-9a-f]+)?$')


def version_from_describe(describe: str):
    """'v1.8.0-7-g2e78fba' → 'v1.15.0', 'v1.8.0' → 'v1.8.0'. None om okänt."""
    m = _DESCRIBE_RE.match((describe or '').strip())
    if not m:
        return None
    major, minor = int(m.group(1)), int(m.group(2))
    since = int(m.group(4) or 0)
    return f'v{major}.{minor + since}.0'


def archive_info():
    """(sha, datum, version eller None) om filen kommer från en
    git-arkiv-zip, annars None."""
    if ARCHIVE_SHA.startswith('$Format') or not ARCHIVE_SHA.strip():
        return None
    version = None
    if not ARCHIVE_DESCRIBE.startswith('$Format'):
        version = version_from_describe(ARCHIVE_DESCRIBE)
    return ARCHIVE_SHA.strip(), ARCHIVE_DATE.strip(), version
