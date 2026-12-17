import sys
import warnings
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
warnings.filterwarnings("ignore", category=UserWarning)

from holdingpattern.config import load_config  # noqa: E402


@pytest.fixture(scope="session")
def cfg():
    c = load_config(environ={})
    # the synthetic training data starts before the real config's data_start; test_train_respects_data_start sets it
    c["model"]["data_start"] = None
    return c


@pytest.fixture(scope="session")
def airport(cfg):
    return cfg.airport_obj
