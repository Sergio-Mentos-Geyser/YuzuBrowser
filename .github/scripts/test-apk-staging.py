"""Test the exact inline workflow staging code without Android SDK or APK builds."""
from pathlib import Path
import os
import re
import subprocess
import tempfile
import textwrap

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
PAYLOAD = b"fake APK for filename test only\x00\xff"


def run_stage(code, app, kind, purpose, label, expected=None, problem=None):
    """Exercise the staging script and verify name, bytes and failure behavior."""
    with tempfile.TemporaryDirectory(prefix="apk-staging-test-") as directory:
        root = Path(directory)
        source = root / "input"
        source.mkdir()
        original = source / "old name.apk"
        if problem == "symlink":
            actual = root / "actual.apk"
            actual.write_bytes(PAYLOAD)
            original.symlink_to(actual)
        elif problem != "missing":
            original.write_bytes(b"" if problem == "empty" else PAYLOAD)
        if problem == "multiple":
            (source / "other.apk").write_bytes(PAYLOAD)
        output = root / "output"
        summary = root / "summary"
        env = dict(os.environ, APP_NAME=app, APK_KIND=kind,
                   APK_PURPOSE=purpose, ISSUE_LABEL=label, APK_DIR=str(source),
                   APK_EXPECTED=("wrong.apk" if problem == "wrong" else
                                 "*" if problem == "wildcard" else original.name),
                   RUNNER_TEMP=str(root), GITHUB_OUTPUT=str(output),
                   GITHUB_STEP_SUMMARY=str(summary))
        if problem == "corrupt":
            # Simulate a copy that succeeds but changes the APK bytes.
            fake_bin = root / "bin"
            fake_bin.mkdir()
            fake_cp = fake_bin / "cp"
            fake_cp.write_text('#!/bin/bash\n/bin/cp "$@" && printf x >> "${!#}"\n')
            fake_cp.chmod(0o755)
            env["PATH"] = str(fake_bin) + os.pathsep + env["PATH"]
        result = subprocess.run(["bash", "-c", code], env=env,
                                capture_output=True, text=True)
        if expected is None:
            assert result.returncode != 0, (kind, purpose, label, problem)
            assert not output.exists(), "Failed staging published an output path"
            return
        assert result.returncode == 0, result.stderr
        target = Path(output.read_text().removeprefix("path=").strip())
        assert target.name == expected, (target.name, expected)
        assert target.parent != source and target.read_bytes() == PAYLOAD
        assert original.read_bytes() == PAYLOAD
        assert "APK: " + expected in summary.read_text()
        assert len(list(target.parent.iterdir())) == 1


def test_resolver(body):
    """Check existing ZIP resolver and newly exported inner-APK label."""
    for issue, label in [("42", "issue-42"), ("", "no-issue"), ("0", "no-issue"),
                         ("01", "no-issue"), ("42 43", "no-issue"), ("42\n43", "no-issue"),
                         ("../42", "no-issue")]:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            env = dict(os.environ, ISSUE=issue, VARIANT="release", RUN_ID="123",
                       ATTEMPT="2", GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2",
                       GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_OUTPUT=str(output))
            subprocess.run(["bash", "-e", "-c", body], env=env, check=True)
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
            assert values["label"] == label, values
            assert re.fullmatch(r"\w+-release-" + label + r"-run123-a2", values["name"]), values


def main():
    staging_count = resolver_count = case_count = 0
    for workflow in sorted(WORKFLOWS.glob("*.yml")):
        text = workflow.read_text()
        # Extract only the marked literal shell body, not YAML expressions or secrets.
        stages = re.findall(r"(?ms)^          # APK-STAGING-BEGIN\n(.*?)^          # APK-STAGING-END$", text)
        assert text.count("path: ${{ steps.staged_apk.outputs.path }}") == len(stages)
        for raw in stages:
            code = textwrap.dedent(raw)
            # The app constant is identical across staging blocks of this workflow.
            app = re.search(r"(?m)^          APP_NAME: (\w+)$", text).group(1)
            cases = [
                ("debug", "verification", "issue-42", f"{app}-issue-42.apk", None),
                ("signed", "verification", "no-issue", f"{app}-no-issue.apk", None),
                ("debug", "verification", "no-issue", f"{app}-no-issue.apk", "wildcard"),
                ("unsigned", "verification", "issue-42", f"{app}-unsigned-issue-42.apk", None),
                ("unsigned", "verification", "no-issue", f"{app}-unsigned-no-issue.apk", None),
                ("signed", "distribution", "issue-42", f"{app}.apk", None),
                ("debug", "distribution", "issue-42", None, None),
                ("unsigned", "distribution", "no-issue", None, None),
                ("signed", "verification", "issue-0", None, None),
                ("signed", "verification", "../bad", None, None),
                ("signed", "unknown", "no-issue", None, None),
                ("wrong", "verification", "no-issue", None, None),
            ]
            cases += [("signed", "verification", "issue-42", None, problem)
                      for problem in ("missing", "multiple", "empty", "symlink", "wrong", "corrupt")]
            for case in cases:
                run_stage(code, app, *case)
            staging_count += 1
            case_count += len(cases)
        # Test each inline issue resolver. FourInARow's existing script has separate tests.
        for block in re.split(r"(?m)^      - ", text):
            if block.startswith("name: Resolve APK artifact name\n"):
                body = textwrap.dedent(block.split("        run: |\n", 1)[1])
                test_resolver(body)
                resolver_count += 1
                case_count += 7
    assert staging_count > 0
    print(f"PASS: {staging_count} staging blocks, {resolver_count} resolvers, {case_count} cases")


if __name__ == "__main__":
    main()
