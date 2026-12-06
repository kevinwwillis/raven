import os
from pathlib import Path

# Tests read the test config, never a real raven.toml (also inherited by receivers the tests start as subprocesses).
os.environ["RAVEN_CONFIG"] = str(Path(__file__).parent / "raven.test.toml")
