"""The Helm chart's two checks in scripts/doc-check.py (ADR-033, 0.120.0): the names its templates
render are held against docs/env-names.md like any file's, and none is a legacy name; the chart's
`version` and `appVersion` are the release's version."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _doc_check():
    spec = importlib.util.spec_from_file_location("doc_check", ROOT / "scripts" / "doc-check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


doc_check = _doc_check()


def test_the_charts_helpers_and_templates_are_scanned() -> None:
    for path in ("deploy/helm/choirbus/templates/_helpers.tpl", "deploy/helm/choirbus/templates/auth.yaml",
                 "deploy/helm/choirbus/values.yaml"):
        assert doc_check.env_scan_kind(path) == "any", path


def test_a_name_the_chart_renders_that_is_unlisted_is_an_error() -> None:
    page = doc_check.env_page()
    read = {"CB_NOT_ON_THE_PAGE_AT_ALL": "deploy/helm/choirbus/templates/auth.yaml"}
    out = doc_check.env_name_errors(page, read, ("", ""))
    assert ("deploy/helm/choirbus/templates/auth.yaml",
            "reads CB_NOT_ON_THE_PAGE_AT_ALL, which docs/env-names.md does not list") in out


def test_a_legacy_name_in_the_chart_is_an_error_and_a_cb_name_is_not() -> None:
    page = doc_check.env_page()
    legacy = sorted((page["old"] - page["new"]) | page["registrar"])
    assert legacy and any(n.startswith("MM_") for n in legacy)
    current = sorted(page["new"])[0]
    out = doc_check.helm_name_errors(page, {legacy[0]: "deploy/helm/choirbus/templates/x.yaml",
                                            current: "deploy/helm/choirbus/templates/y.yaml"})
    assert out == [("deploy/helm/choirbus/templates/x.yaml",
                    f"renders {legacy[0]}, a legacy name: the chart uses the CB_ names")]


def test_the_charts_version_and_app_version_are_the_releases() -> None:
    ok = "apiVersion: v2\nname: choirbus\nversion: 0.120.0\nappVersion: \"0.120.0\"  # the release\n"
    assert doc_check.chart_version_errors(ok, "0.120.0") == []
    assert doc_check.chart_version_errors(ok, "0.119.0") == [
        "version 0.120.0, plugin is 0.119.0", "appVersion 0.120.0, plugin is 0.119.0"]
    # on a release branch before the bump: the plugin is still the last release, the CHANGELOG opens the next
    assert doc_check.chart_version_errors(ok, "0.119.0", "0.120.0") == []
    assert doc_check.chart_version_errors(ok, "0.119.0", "0.121.0") == [
        "version 0.120.0, plugin is 0.119.0", "appVersion 0.120.0, plugin is 0.119.0"]
    assert doc_check.opening_version("# Changelog\n\n## 0.120.0\n\n## 0.119.0\n") == "0.120.0"
    assert doc_check.opening_version("# Changelog\n") == ""
    assert doc_check.chart_version_errors("name: choirbus\n", "0.120.0") == [
        "version missing, plugin is 0.120.0", "appVersion missing, plugin is 0.120.0"]


def test_the_repository_has_no_chart_error_today() -> None:
    """Without deploy/helm (before the chart lands) the checks have nothing to say; with it, they pass."""
    page = doc_check.env_page()
    files = [f for f in doc_check.repo_files() if f.startswith(doc_check.HELM_DIR)]
    assert doc_check.helm_name_errors(page, doc_check.env_code_names(files)) == []
