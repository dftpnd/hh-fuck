from .base import ChatMessage, Listing, SiteAdapter
from .example_site import ExampleSiteAdapter
from .hh import HhAdapter

# Реестр адаптеров по имени сайта (site.name в config.yaml).
ADAPTERS = {
    "example": ExampleSiteAdapter,
    "hh": HhAdapter,
}

__all__ = [
    "ChatMessage",
    "Listing",
    "SiteAdapter",
    "ExampleSiteAdapter",
    "HhAdapter",
    "ADAPTERS",
]
