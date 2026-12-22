import logging


def configure_logging() -> None:
    """Send application logs (INFO and up) to stderr, and silence uvicorn's access log.

    Python drops INFO records unless something configures logging, and uvicorn only
    configures its own loggers. uvicorn's access log prints full URLs, query strings included
    (search terms, one-time sign-in codes); our own request log in app.security replaces it.
    Does nothing to handlers that are already set up (tests, other hosts).
    """
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    access = logging.getLogger("uvicorn.access")
    access.disabled = True
    access.propagate = False
