"""Load the country models before Modal takes the workers' memory snapshot.

``SimulationWorker`` and ``SimulationSegmentWorker`` in ``src/modal/app.py``,
and the v2 workers in ``src/modal/v2_app.py``, run
:func:`preload_country_models` in their ``@modal.enter(snap=True)`` hook.
Modal runs that hook in every container that isn't restored, and takes the
memory snapshot from such a container when it starts it with snapshots
enabled. Every container restored from the snapshot starts with the hook's
results already in memory:

- the country packages, whose import builds each country's tax-benefit
  system;
- policyengine.py's model objects for each country. The UK model's import
  also certifies its data: it reads the data release manifest from Hugging
  Face over one HTTPS request that closes when it returns;
- the US data's certification. From .py 6.21.0 the US model certifies at its
  first data lookup rather than when imported, so the preload calls it: it
  hashes the installed policyengine-us package's parameters, variables,
  entities, system and programs files (12,259 files in 2.2.2), which took 25
  to 49 s on a laptop, then reads the data release manifest over one HTTPS
  request that closes when it returns;
- the certified SPM capability and its forecast, which the first US call
  would otherwise load.

The preload configures no observability. Telemetry is configured per call,
after the restore, so each restored container reports its own process
identity.
"""

import logging
from collections.abc import Iterable
from importlib import import_module
from types import ModuleType

from policyengine_simulation_contract.spm import SPMInputError

logger = logging.getLogger(__name__)

COUNTRY_MODEL_MODULES = {
    "us": ("policyengine_us", "policyengine.tax_benefit_models.us"),
    "uk": ("policyengine_uk", "policyengine.tax_benefit_models.uk"),
}


def preload_country_models(countries: Iterable[str] = ("us", "uk")) -> None:
    """Import ``countries``' models, then certify US data and fill the SPM cache.

    The run_simulation app's workers load both countries. Each of the v2
    app's workers loads only its image's country, and only the US workers
    certify the US data and fill the SPM cache, since SPM is a US measure.

    Nothing here may stop a container from starting: a failure leaves that
    work to the calls that need it, as before the preload. A country whose
    models fail to import is skipped, so the other country's calls keep their
    preloaded models, and Python discards a failed import, so each call of the
    skipped country imports its models again and fails as it would have. A
    failed US certification is left to the first US data lookup, which
    certifies again. The SPM check caches only a successful result, so each
    call that needs SPM repeats a failed check.
    """
    countries = tuple(countries)
    model_modules: dict[str, ModuleType] = {}
    for country, module_names in COUNTRY_MODEL_MODULES.items():
        if country not in countries:
            continue
        module: ModuleType | None = None
        for module_name in module_names:
            try:
                module = import_module(module_name)
            except Exception:  # noqa: BLE001  # left to the country's own calls
                logger.warning(
                    "%s models not preloaded: importing %s failed, so each %s "
                    "call imports them itself",
                    country.upper(),
                    module_name,
                    country.upper(),
                    exc_info=True,
                )
                break
        else:
            # The last module named is .py's model module for the country.
            if module is not None:
                model_modules[country] = module
    if "us" not in countries:
        return
    if "us" in model_modules:
        _certify_us_data(model_modules["us"])
    from policyengine_simulation_executor import spm

    try:
        spm.runtime_spm_capability()
    except SPMInputError as error:
        logger.warning(
            "SPM capability not preloaded; each call that needs it raises %s",
            error.code,
        )
    except Exception:  # noqa: BLE001  # left to each call that needs SPM
        logger.warning(
            "SPM capability not preloaded; each call that needs it checks again",
            exc_info=True,
        )


def _certify_us_data(us_model_module: ModuleType) -> None:
    """Certify the bundled US data against the installed policyengine-us.

    Until .py 6.21.0, importing the US model did this. Done here, its result
    is in the snapshot, so a restored container's first US call doesn't hash
    the package again. A failure is left to the first US data lookup.
    """
    try:
        us_model_module.model.require_data_certification()
    except Exception:  # noqa: BLE001  # left to the first US data lookup, which certifies again
        logger.warning(
            "US data not certified before the snapshot, so each container's "
            "first US data lookup certifies it",
            exc_info=True,
        )
