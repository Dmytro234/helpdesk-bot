"""Exit 0, якщо heartbeat-файл оновлювався за останні MAX_AGE секунд.
Використовується в Docker HEALTHCHECK, а пізніше в k8s livenessProbe (exec)."""
import sys
import time
from pathlib import Path

from app.common.config import get_settings

MAX_AGE = 60

path = Path(get_settings().bot_heartbeat_file)
try:
    age = time.time() - path.stat().st_mtime
except FileNotFoundError:
    sys.exit("no heartbeat yet")
sys.exit(0 if age < MAX_AGE else f"heartbeat is {age:.0f}s old")
