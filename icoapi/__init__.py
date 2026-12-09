"""ICOapi: REST and WebSocket API for the ICOtronic system"""

try:
    import icoremote
except ImportError as error:
    raise ImportError(
        "ICOapi needs ICOremote, which is not on PyPI. Install it first:\n"
        '  pip install "git+https://github.com/MyTooliT/ICOremote.git@0.1.2"'
    ) from error
