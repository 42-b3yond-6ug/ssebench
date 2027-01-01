from ssebench import settings
from ssebench.version import VERSION

# Prefix of every image SSEBench builds or pulls; override it to use another registry.
REGISTRY = settings.get("SSEBENCH_REGISTRY", "ghcr.io/42-b3yond-6ug/ssebench").rstrip("/")

# A name that `ssebench dataset verify --prune` gives its runs, to keep the images they build apart.
IMAGE_SCOPE_ENV = "SSEBENCH_IMAGE_SCOPE"
# Prefix of the images built for one task: its case, tool and agent images.
TASK_IMAGES = "/".join(filter(None, (REGISTRY, settings.get(IMAGE_SCOPE_ENV))))

# Tag of the tool layer, sidecar runtime and agent images this version builds.
TAG = VERSION
