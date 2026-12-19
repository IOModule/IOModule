"""Version and repository constants for IO Agent."""

APP_NAME = "IO"
APP_TITLE = "IO Multi-Platform Agent"
APP_AUTHOR = "nelhorr"
__version__ = "1.0.4"
RELEASE_DATE = "2026-12-19"

GITHUB_OWNER = "IOModule"
GITHUB_REPO_NAME = "IOModule"
GITHUB_REPO = f"{GITHUB_OWNER}/{GITHUB_REPO_NAME}"
GITHUB_URL = f"https://github.com/{GITHUB_REPO}"
DEFAULT_FILE_SHARE_PORT = 8787
DEFAULT_NTFY_SERVER = "https://ntfy.sh"
DEFAULT_NTFY_TOPIC = "io-agent-nelhorr-20261219"

# Firebase Spark (Free Tier) optimized intervals:
# - Heartbeat every 60s = ~1,440 writes/day per device (10+ devices fit in 20k/day)
# - Idle poll every 15s using incremental timestamp queries (reads only NEW docs)
# - Active poll every 4s while the IO dashboard window is visibly open
HEARTBEAT_INTERVAL_SEC = 60
POLL_INTERVAL_SEC = 15
POLL_INTERVAL_ACTIVE_SEC = 4
DEVICE_REFRESH_IDLE_SEC = 20
ONLINE_TIMEOUT_SEC = 150
DEFAULT_RETENTION_DAYS = 30
CLEANUP_INTERVAL_SEC = 12 * 3600
