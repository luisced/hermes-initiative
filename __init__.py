"""Hermes plugin entry point: six private tools, the /initiative command and ``hermes initiative``."""
import logging


def register(ctx):
    from .initiative.setup import register as command
    command(ctx)
    try:
        from .initiative.private_tools import register as tools
    except (OSError, ValueError) as error:  # broken settings: the command above stays, to repair or uninstall
        logging.getLogger(__name__).error('Initiative tools are off: %s', error)
        return
    tools(ctx)
