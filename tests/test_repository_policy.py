import pathlib
import re


ROOT = pathlib.Path(__file__).parents[1]


def test_external_actions_are_pinned_to_commit_shas():
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        workflow = path.read_text(encoding="utf-8")
        for reference in re.findall(r"uses:\s+([^\s#]+)", workflow):
            if reference.startswith("./"):
                continue
            assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", reference), (
                f"{path.name}: mutable action reference {reference}"
            )


def test_workflows_do_not_set_info_zip_option_env_vars():
    # zip/unzip read ZIP, ZIPOPT, UNZIP and UNZIPOPT as default command-line options, so a
    # variable holding an archive name breaks every zip call in that step (v0.1.0 release).
    pattern = re.compile(r"^\s*(ZIP|ZIPOPT|UNZIP|UNZIPOPT)\s*:", re.M)
    for wf in (ROOT / ".github").rglob("*.yml"):
        assert not pattern.search(wf.read_text(encoding="utf-8")), f"{wf}: rename the env var"


def test_agent_rules_keep_the_git_workflow():
    rules = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "## Git workflow" in rules
    for rule in ("One PR per change", "Merge order", "Conventional Commits",
                 "No direct commits to the default branch"):
        assert rule in rules, f"CLAUDE.md lost the rule: {rule}"
