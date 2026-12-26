"""Error endpoint metadata (pesan id+en di `app.framework.errors._MESSAGES`)."""

from app.framework.errors import RecordError


class MetaModelUnknown(RecordError):
    """Key tak dikenal, modul nonaktif, atau tanpa permission `view`: satu 404 identik."""

    code = "meta.model_unknown"
    status_code = 404
