"""Repository for the append-only Astra run record."""

from app.database.models import AstraRun
from app.database.repositories.base import BaseRepository


class AstraRunsRepository(BaseRepository[AstraRun]):
    model = AstraRun


astra_runs_repository = AstraRunsRepository()
