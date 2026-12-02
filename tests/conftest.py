import sys
import warnings
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
warnings.filterwarnings("ignore", category=UserWarning)

from holdingpattern.config import load_config  # noqa: E402


@pytest.fixture(scope="session")
def cfg():
    return load_config(environ={})


@pytest.fixture(scope="session")
def airport(cfg):
    return cfg.airport_obj
