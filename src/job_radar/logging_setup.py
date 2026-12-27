import sys

from loguru import logger

_CONSOLE_FORMAT = (
    "<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | <level>{message}</level>"
)


def configure_logging(level: str) -> None:
    logger.remove()  # drop loguru's default DEBUG handler
    logger.add(sys.stderr, level=level, format=_CONSOLE_FORMAT)
