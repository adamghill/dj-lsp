"""
Model loading and caching.

Models are read by a short-lived child process (``model_worker``), never in the server's own
process. Django's app registry can't be set up twice, so a syntax error in the user's project
would otherwise break ORM features until the server restarts, and an edited model would never be
seen. See docs/adr/0001-load-models-in-a-child-process.md.

``introspect_models`` runs in the child; ``ModelLoader`` runs in the server.
"""

import logging
import os
import pickle
import subprocess
import sys
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from dj_lsp.orm.feature_detection import DJANGO_AVAILABLE
from dj_lsp.orm.field_analyzer import FieldAnalysis, FieldAnalyzer
from dj_lsp.orm.manager_analyzer import ManagerCapabilityAnalyzer

logger = logging.getLogger(__name__)

WORKER_TIMEOUT_SECONDS = 60
# After a failed load, how long completions wait before trying again. A save retries at once.
RETRY_SECONDS = 30

# These take a reverse relation's accessor (book_set); every other operation takes its query
# name (book).
LOADING_OPERATIONS = frozenset({"select_related", "prefetch_related"})


@dataclass
class ManagerInfo:
    """Information about a Django model manager."""

    name: str
    type: str  # "DefaultManager" or "CustomManager"
    manager_class: str
    manager_module: str
    is_default: bool
    description: str
    operations: set[str] = field(default_factory=set)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary format."""
        return {
            "name": self.name,
            "type": self.type,
            "manager_class": self.manager_class,
            "manager_module": self.manager_module,
            "is_default": self.is_default,
            "description": self.description,
        }


@dataclass
class ModelInfo:
    """Comprehensive information about a Django model."""

    app_label: str
    model_name: str
    verbose_name: str
    verbose_name_plural: str | None
    fields: dict[str, FieldAnalysis] = field(default_factory=dict)
    managers: dict[str, ManagerInfo] = field(default_factory=dict)
    docstring: str | None = None

    def for_operation(self, operation_name: str) -> "ModelInfo":
        """This model with its fields keyed by the names the operation accepts."""
        if operation_name not in LOADING_OPERATIONS:
            return self
        return replace(
            self,
            fields={analysis.accessor or name: analysis for name, analysis in self.fields.items()},
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary format."""
        result = {
            "app_label": self.app_label,
            "model_name": self.model_name,
            "verbose_name": self.verbose_name,
            "fields": {name: field_info.to_dict() for name, field_info in self.fields.items()},
            "managers": {
                name: manager_info.to_dict() for name, manager_info in self.managers.items()
            },
        }
        if self.verbose_name_plural:
            result["verbose_name_plural"] = self.verbose_name_plural
        if self.docstring:
            result["docstring"] = self.docstring
        return result


# ─────────────────────────────────────────────────────────────
# IN THE CHILD PROCESS (after django.setup())
# ─────────────────────────────────────────────────────────────


def introspect_models() -> dict[str, ModelInfo]:
    """Analyze every installed model. Holds only plain values, so the result can be pickled."""
    from django.apps import apps

    models: dict[str, ModelInfo] = {}
    for model in apps.get_models():
        try:
            models[model.__name__] = _analyze_model(model)
        except Exception as e:  # noqa: BLE001 - introspecting a model runs the user's app code
            logger.warning("Could not analyze model %s: %s", model.__name__, e)
    return models


def _analyze_model(model: Any) -> ModelInfo:
    from django.db.models import Field

    opts = model._meta
    fields = {
        django_field.name: FieldAnalyzer.analyze_field(django_field)
        for django_field in opts.get_fields()
        if isinstance(django_field, Field)
    }

    for relation in opts.related_objects:
        fields[relation.name] = FieldAnalysis(
            type="RelatedManager",
            name=relation.name,
            verbose_name=relation.name,
            help_text="",
            null=False,
            blank=False,
            default=None,
            related_model=relation.related_model.__name__,
            related_app=relation.related_model._meta.app_label,
            accessor=relation.get_accessor_name(),
        )

    return ModelInfo(
        app_label=opts.app_label,
        model_name=model.__name__,
        verbose_name=str(opts.verbose_name),
        verbose_name_plural=str(opts.verbose_name_plural),
        fields=fields,
        managers=_analyze_managers(model),
        docstring=str(model.__doc__) if model.__doc__ else None,
    )


def _analyze_managers(model: Any) -> dict[str, ManagerInfo]:
    managers_map = model._meta.managers_map
    default_name = model._meta.default_manager_name or next(iter(managers_map), None)
    analyzer = ManagerCapabilityAnalyzer()

    return {
        name: ManagerInfo(
            name=name,
            type="DefaultManager" if name == default_name else "CustomManager",
            manager_class=manager.__class__.__name__,
            manager_module=manager.__class__.__module__,
            is_default=name == default_name,
            description=f"{'Default' if name == default_name else 'Custom'} manager for {model.__name__}",
            operations=set(analyzer.analyze_manager_capabilities(manager)["operations"]),
        )
        for name, manager in managers_map.items()
    }


# ─────────────────────────────────────────────────────────────
# IN THE SERVER
# ─────────────────────────────────────────────────────────────


def find_project_roots(workspace_paths: Iterable[str]) -> list[str]:
    """The folders to import the project from: where manage.py is, at most one level down."""
    roots: list[str] = []
    for workspace_path in workspace_paths:
        path = Path(workspace_path)
        if (path / "manage.py").exists():
            roots.append(str(path))
            continue
        nested = sorted(str(manage_py.parent) for manage_py in path.glob("*/manage.py"))
        roots.extend(nested or [str(path)])
    return roots


def _run_worker(project_roots: list[str]) -> tuple[dict[str, ModelInfo], set[str]] | None:
    """The project's models and the files Django imported, or None if Django can't be set up."""
    paths = [path for path in [*sys.path, *project_roots] if path]
    try:
        result = subprocess.run(
            [sys.executable, "-m", "dj_lsp.orm.model_worker"],
            # The server's stdin carries LSP messages: the child must not read them.
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(paths)},
            timeout=WORKER_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.error("Could not load Django models: %s", e)
        return None

    if result.returncode != 0:
        logger.error("Could not load Django models (the error is above)")
        return None
    return pickle.loads(result.stdout)  # noqa: S301 - written by our own child process


class ModelLoader:
    """Loads the project's models and keeps the last good result."""

    def __init__(self) -> None:
        self.project_roots: list[str] = []
        self._models: dict[str, ModelInfo] = {}
        self._files: set[str] = set()
        self._loaded = False
        self._failed = False
        self._retry_at = 0.0
        self._refresh_lock = threading.Lock()
        self._refresh_wanted = False
        self._refresh_running = False

    def load_models(self) -> dict[str, ModelInfo]:
        """The project's models by class name. The first call loads them."""
        if not self._loaded and time.monotonic() >= self._retry_at:
            self._load()
        return self._models

    def get_model_info(self, model_name: str) -> ModelInfo | None:
        """One model by class name."""
        return self.load_models().get(model_name)

    def file_saved(self, path: str) -> None:
        """Reload in the background if the file is part of the project, or the last load failed."""
        if not self._failed and os.path.realpath(path) not in self._files:
            return

        with self._refresh_lock:
            self._refresh_wanted = True
            if self._refresh_running:
                return
            self._refresh_running = True
        threading.Thread(target=self._refresh, name="dj-lsp-models", daemon=True).start()

    def _refresh(self) -> None:
        """Load until no save has arrived since the last load started."""
        while True:
            with self._refresh_lock:
                if not self._refresh_wanted:
                    self._refresh_running = False
                    return
                self._refresh_wanted = False
            self._load()

    def _load(self) -> None:
        if not DJANGO_AVAILABLE:
            return
        if not os.environ.get("DJANGO_SETTINGS_MODULE"):
            logger.warning("DJANGO_SETTINGS_MODULE is not set: no ORM completions")
            self._retry_at = float("inf")
            return

        result = _run_worker(self.project_roots)
        if result is None:
            # Keep the last good models: the project is often broken for a moment mid-edit.
            self._failed = True
            self._retry_at = time.monotonic() + RETRY_SECONDS
            return

        self._models, self._files = result
        self._loaded = True
        self._failed = False
        logger.info("Loaded %d models", len(self._models))
