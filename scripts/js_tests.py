"""Run the browser-script tests (tests/js) with Playwright's bundled Node and enforce 90% coverage."""
import os
import subprocess
import sys

import playwright

NODE = os.path.join(os.path.dirname(playwright.__file__), "driver", "node")
THRESHOLD = "90"

if __name__ == "__main__":
    command = [NODE, "--test", "--experimental-test-coverage",
               "--test-coverage-include=src/web_autopilot/web/static/*.js",
               f"--test-coverage-lines={THRESHOLD}", f"--test-coverage-branches={THRESHOLD}",
               f"--test-coverage-functions={THRESHOLD}", "tests/js/*.test.mjs"]
    sys.exit(subprocess.run(command, check=False).returncode)
