"""Versionsinformation för källkod som laddats ner som zip från GitHub.

En zip från GitHub ("Code → Download ZIP") eller `git archive` saknar
git-historik, så versionen kan inte frågas fram ur git. Med `export-subst`
i .gitattributes ersätter git platshållarna nedan med commit-id och datum
när zip-filen skapas. I ett klonat repo står platshållarna kvar orörda —
där används git direkt i stället (se pension_planner.get_app_version).
"""

ARCHIVE_SHA = '$Format:%h$'
ARCHIVE_DATE = '$Format:%cs$'


def archive_info():
    """(sha, datum) om filen kommer från en git-arkiv-zip, annars None."""
    if ARCHIVE_SHA.startswith('$Format') or not ARCHIVE_SHA.strip():
        return None
    return ARCHIVE_SHA.strip(), ARCHIVE_DATE.strip()
