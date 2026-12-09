"""State of an S3 remote target (the counterpart of ``TridentHandler``)"""

from icoremote.s3.store import S3Store


class RemoteHandler:
    """Singleton wrapper for the store of an S3 target

    ``enabled`` and ``healthy`` for the system state live in
    ``TridentHandler.feature`` (one state field for any kind of target).
    """

    store: S3Store | None = None
    error: str | None = None
    """Why the last setup or the last connection check failed"""

    @classmethod
    def clear(cls) -> None:
        """Forget the store (and close its connections)"""

        if cls.store is not None:
            cls.store.revoke_auth()
        cls.store = None
        cls.error = None

    @classmethod
    def is_s3(cls) -> bool:
        """``True`` if the target is an S3 target with a store"""

        return cls.store is not None


async def get_remote_store() -> S3Store | None:
    """The store of the S3 target (``None``: none, or Trident)"""

    return RemoteHandler.store
