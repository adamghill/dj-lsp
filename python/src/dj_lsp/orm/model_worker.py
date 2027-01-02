"""
The child process that reads the project's models: ``python -m dj_lsp.orm.model_worker``.

Sets Django up, then writes the pickled models and the files Django imported to stdout.
"""

import logging
import os
import pickle
import sys

logger = logging.getLogger(__name__)


def main() -> int:
    """Return the exit code: 0 when the models were written."""
    # Anything the user's project prints goes to stderr, so stdout carries only the pickle.
    output = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    logging.basicConfig(level=logging.INFO, format="[dj-lsp] %(message)s")

    import django

    from dj_lsp.orm.model_loader import introspect_models

    try:
        django.setup()
    except Exception as e:  # noqa: BLE001 - importing the user's project runs their code
        logger.error("Django setup failed: %s: %s", type(e).__name__, e)
        return 1

    models = introspect_models()
    files = {
        os.path.realpath(path)
        for module in list(sys.modules.values())
        if (path := getattr(module, "__file__", None))
    }
    with output:
        pickle.dump((models, files), output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
