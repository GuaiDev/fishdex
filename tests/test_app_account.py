"""Run the account client tests under the normal pytest gate."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_account_node_suite():
    result = subprocess.run(
        [
            "node",
            "--test",
            str(ROOT / "tests/js/account.test.mjs"),
            str(ROOT / "tests/js/account_connect.test.mjs"),
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
