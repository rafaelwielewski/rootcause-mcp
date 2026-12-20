import logging
import sys

LOGGER_NAME = 'rootcause_mcp'


def configure_stderr_logger(level: str = 'WARNING') -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    resolved_level = getattr(logging, level.upper(), logging.WARNING)
    logger.setLevel(resolved_level)
    logger.propagate = False

    if not logger.handlers:
        # MCP stdio uses stdout for JSON-RPC frames; diagnostic logs must stay on stderr.
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter('[%(asctime)s] %(levelname)s %(name)s: %(message)s'))
        logger.addHandler(handler)

    return logger


logger = configure_stderr_logger()
