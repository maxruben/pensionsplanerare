"""Automatiska tester. Kör från repots rot:

    python -m unittest -v

Testerna använder bara påhittad data (se fixtures.py).
"""

import os
import sys

# Låt testmodulerna importera både appens moduler (repots rot) och
# fixtures.py, oavsett hur unittest startas.
_here = os.path.dirname(os.path.abspath(__file__))
for _p in (_here, os.path.dirname(_here)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
