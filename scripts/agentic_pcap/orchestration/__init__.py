"""Interactively orchestrate benchmark batches across configured providers.

The orchestrator starts and stops vLLM servers when needed, then delegates
benchmark execution to the matrix runner so scoring, exports, PCAP cleanup, and
dashboard generation remain centralized in the runner.
"""

from ..paths import PROJECT_ROOT as PROJECT_ROOT
from ..runs import parse_run_selection as parse_run_selection
from .cli import *  # noqa: F401,F403
from .commands import *  # noqa: F401,F403
from .config import *  # noqa: F401,F403
from .engine import *  # noqa: F401,F403
from .interaction import *  # noqa: F401,F403
from .models import *  # noqa: F401,F403
from .remote import *  # noqa: F401,F403
from .repair import *  # noqa: F401,F403
from .runner_protocol import *  # noqa: F401,F403
from .state import *  # noqa: F401,F403
