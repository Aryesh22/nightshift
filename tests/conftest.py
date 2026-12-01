"""Keep the offline test suite independent of a developer's local .env model overrides.

nightshift.config loads .env once, on import. NIGHTSHIFT_<TIER>_MODEL / _PRICES set there
would change the model IDs and prices build_models() returns, including in test modules
that build models at import time, so they are removed here, before any test module loads.
"""

import os

import nightshift.config as config

for _name in list(os.environ):
    if _name.startswith("NIGHTSHIFT_") and _name.endswith(("_MODEL", "_PRICES")):
        del os.environ[_name]
config.MODELS = config.build_models()
