"""ModelLoader against real projects on disk, through its real child process."""

import time

import pytest

from dj_lsp.orm import model_loader
from dj_lsp.orm.model_loader import ModelLoader, find_project_roots

SETTINGS = """
SECRET_KEY = "x"
INSTALLED_APPS = ["loader_shop"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
"""
MODELS = """
from django.db import models


class Book(models.Model):
    title = models.CharField(max_length=50)
"""


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A workspace whose Django project is one level down, in backend/."""
    backend = tmp_path / "backend"
    (backend / "loader_shop").mkdir(parents=True)
    (backend / "manage.py").touch()
    (backend / "loader_settings.py").write_text(SETTINGS)
    (backend / "loader_shop" / "__init__.py").touch()
    (backend / "loader_shop" / "models.py").write_text(MODELS)
    monkeypatch.setenv("DJANGO_SETTINGS_MODULE", "loader_settings")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")  # edits within a second must be seen
    return tmp_path


@pytest.fixture
def loader(workspace):
    loader = ModelLoader()
    loader.project_roots = find_project_roots([str(workspace)])
    return loader


@pytest.fixture
def models_file(workspace):
    return workspace / "backend" / "loader_shop" / "models.py"


def wait_until(condition, timeout=30):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def test_finds_a_project_one_level_down(workspace, loader):
    assert loader.project_roots == [str(workspace / "backend")]
    assert set(loader.load_models()) == {"Book"}


def test_project_roots_prefer_the_workspace_itself(tmp_path):
    (tmp_path / "manage.py").touch()
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "manage.py").touch()

    assert find_project_roots([str(tmp_path)]) == [str(tmp_path)]


def test_project_roots_without_manage_py(tmp_path):
    assert find_project_roots([str(tmp_path)]) == [str(tmp_path)]


def test_recovers_from_a_syntax_error_at_first_load(loader, models_file):
    models_file.write_text(MODELS + "\nclass Broken(\n")
    assert loader.load_models() == {}

    models_file.write_text(MODELS)
    loader.file_saved(str(models_file))

    wait_until(lambda: "Book" in loader.load_models())


def test_saving_models_reloads_them_and_a_broken_save_keeps_the_last_good_ones(loader, models_file):
    assert set(loader.load_models()["Book"].fields) == {"id", "title"}

    models_file.write_text(MODELS + "\nclass Broken(\n")
    loader.file_saved(str(models_file))
    wait_until(lambda: loader._failed)
    assert set(loader.load_models()["Book"].fields) == {"id", "title"}

    models_file.write_text(MODELS + "    pages = models.IntegerField(default=1)\n")
    loader.file_saved(str(models_file))
    wait_until(lambda: "pages" in loader.load_models()["Book"].fields)
    assert loader.load_models()["Book"].fields["pages"].default == "1"


def test_saving_a_file_outside_the_project_does_not_reload(loader, workspace, monkeypatch):
    loader.load_models()
    monkeypatch.setattr(model_loader, "_run_worker", lambda roots: pytest.fail("reloaded"))

    loader.file_saved(str(workspace / "script.py"))

    assert not loader._refresh_running


def test_a_failed_load_is_not_retried_on_every_request(loader, models_file, monkeypatch):
    calls = []
    monkeypatch.setattr(model_loader, "_run_worker", lambda roots: calls.append(roots))

    loader.load_models()
    loader.load_models()

    assert len(calls) == 1


def test_output_printed_by_the_project_does_not_break_the_load(loader, workspace):
    settings = workspace / "backend" / "loader_settings.py"
    settings.write_text(SETTINGS + '\nprint("hello", flush=True)\n')

    assert "Book" in loader.load_models()
