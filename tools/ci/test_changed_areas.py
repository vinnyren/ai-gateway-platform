from changed_areas import AREAS, changed_areas

NONE = dict.fromkeys(AREAS, False)


def test_docs_only_runs_nothing_heavy() -> None:
    assert changed_areas(["docs/adr/0001.md", "CONTEXT.md", "README.md"]) == NONE


def test_frontend_only_skips_python_helm_and_litellm() -> None:
    assert changed_areas(["apps/portal_web/src/App.vue"]) == {
        **NONE,
        "web": True,
        "web_e2e": True,
        "k8s": True,
    }


def test_backend_change_runs_everything_but_web_unit_and_helm() -> None:
    assert changed_areas(["apps/portal_api/src/portal_api/alerts.py"]) == {
        **NONE,
        "python": True,
        "web_e2e": True,
        "k8s": True,
    }


def test_shared_package_also_rebuilds_litellm_image() -> None:
    result = changed_areas(["packages/gateway_ext/src/gateway_ext/usage.py"])
    assert result["litellm"] and result["python"] and not result["helm"]


def test_chart_change_runs_helm_and_kind_only() -> None:
    assert changed_areas(["deploy/helm/gateway-platform/values.yaml"]) == {
        **NONE,
        "helm": True,
        "k8s": True,
    }


def test_workflow_or_this_script_runs_all() -> None:
    everything = dict.fromkeys(AREAS, True)
    assert changed_areas([".github/workflows/ci.yml"]) == everything
    assert changed_areas(["tools/ci/changed_areas.py"]) == everything


def test_blank_lines_are_ignored() -> None:
    assert changed_areas(["", "  \n"]) == NONE


def test_model_probe_runs_offline_tests() -> None:
    assert changed_areas(["tools/model_probe/bridge.py"]) == {**NONE, "python": True}
