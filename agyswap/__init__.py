try:  # keep the reported version in lock-step with the installed distribution
    from importlib.metadata import PackageNotFoundError, version as _dist_version

    try:
        __version__ = _dist_version("agy-swap")
    except PackageNotFoundError:  # running from a source checkout
        __version__ = "0.6.0"
except Exception:  # pragma: no cover - very old interpreters
    __version__ = "0.6.0"


def configure_stdio() -> None:
    """Force UTF-8 stdio so a non-UTF-8 Windows locale cannot raise on output.

    agy-swap prints characters outside the legacy code pages (``✓``, ``━``,
    ``↻``).  On a GBK/CP936 machine any stdout that is not a real console --
    pipes, redirections, Git Bash, SSH -- is encoded cp936, and writing those
    characters raises ``UnicodeEncodeError``.  Reconfiguring the streams in
    place fixes every consumer, including objects that captured the stream
    before this ran.
    """
    import sys

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            reconfigure = getattr(stream, "reconfigure", None)
            if callable(reconfigure):
                reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


__all__ = ["__version__", "configure_stdio"]
