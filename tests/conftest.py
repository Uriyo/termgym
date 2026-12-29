import os

import pytest

from termgym.sandbox import SandboxError, ensure_image


@pytest.fixture(scope="session")
def image() -> str:
    try:
        return ensure_image()
    except SandboxError as exc:
        if os.environ.get("CI"):
            raise  # a skipped sandbox test must never look like a pass in CI
        pytest.skip(f"Docker is not available: {exc}")
