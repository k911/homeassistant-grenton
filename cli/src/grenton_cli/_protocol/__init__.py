"""Use the integration's protocol source when run from a checkout."""

from pathlib import Path

_package = Path(__file__).resolve().parent
if not (_package / "domain").is_dir():
    _integration = _package.parents[3] / "custom_components" / "homeassistant_grenton"
    if _integration.is_dir():
        __path__.append(str(_integration))
