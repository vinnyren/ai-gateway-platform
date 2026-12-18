from pathlib import Path

from check_action_pins import main, problems

SHA = "11d5960a326750d5838078e36cf38b85af677262"


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "w.yml"
    path.write_text(body, encoding="utf-8")
    return path


def test_pinned_with_version_comment_passes(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        f"steps:\n  - uses: actions/checkout@{SHA} # v4.4.0\n"
        f"  - name: x\n    uses: actions/checkout@{SHA}  # v4.4.0\n",
    )
    assert problems(path) == []


def test_mutable_tag_and_branch_rejected(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "steps:\n"
        "  - uses: actions/checkout@v4\n"
        "  - uses: org/act@main\n"
        "  - uses: org/act@abc1234 # v1\n",
    )
    assert len(problems(path)) == 3


def test_missing_version_comment_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, f"steps:\n  - uses: actions/checkout@{SHA}\n")
    assert "版本注释" in problems(path)[0]


def test_local_and_digest_refs_allowed(tmp_path: Path) -> None:
    digest = "0" * 64
    path = _write(
        tmp_path,
        f"steps:\n  - uses: ./.github/actions/x\n  - uses: docker://alpine@sha256:{digest}\n",
    )
    assert problems(path) == []


def test_repository_workflows_are_pinned() -> None:
    root = Path(__file__).resolve().parents[2] / ".github" / "workflows"
    assert main(["check", str(root)]) == 0
