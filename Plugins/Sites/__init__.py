# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

import os
import importlib
import logging

logger = logging.getLogger(__name__)

# Automatically expose all site plugins when the folder is imported
__all__ = []

plugins_dir = os.path.dirname(__file__)
for file in os.listdir(plugins_dir):
    if file.endswith(".py") and file != "__init__.py":
        plugin_name = file[:-3]
        __all__.append(plugin_name)
        try:
            importlib.import_module(f".{plugin_name}", package=__name__)
        except Exception as e:
            logger.error(f"Failed to auto-load site plugin '{plugin_name}': {e}")

logger.info(f"Successfully mapped and synchronized {len(__all__)} site scrapers inside Plugins/Sites.")