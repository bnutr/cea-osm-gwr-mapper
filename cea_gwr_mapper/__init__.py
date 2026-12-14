"""Install into the Python environment used by City Energy Analyst 4."""

from cea.plugin import CeaPlugin


class GWRMapperPlugin(CeaPlugin):
    """Expose the Swiss GWR Mapper to CEA's tool registry."""
