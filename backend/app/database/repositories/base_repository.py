from __future__ import annotations

from typing import Generic, TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.base import Base


ModelType = TypeVar("ModelType", bound=Base)


class BaseRepository(Generic[ModelType]):
    """
    Base repository providing common CRUD operations.
    """

    def __init__(
        self,
        session: Session,
        model: type[ModelType],
    ) -> None:
        self.session = session
        self.model = model

    def get(
        self,
        entity_id: int,
    ) -> ModelType | None:
        """
        Retrieve an entity by its primary key.
        """

        return self.session.get(
            self.model,
            entity_id,
        )

    def get_all(
        self,
    ) -> list[ModelType]:
        """
        Retrieve all entities.
        """

        return list(
            self.session.scalars(
                select(self.model)
            )
        )

    def create(
        self,
        entity: ModelType,
    ) -> ModelType:
        """
        Persist a new entity.
        """

        self.session.add(entity)
        self.session.flush()

        return entity

    def update(
        self,
        entity: ModelType,
    ) -> ModelType:
        """
        Update an existing entity.
        """

        self.session.flush()

        return entity

    def delete(
        self,
        entity: ModelType,
    ) -> None:
        """
        Delete an entity.
        """

        self.session.delete(entity)

    def exists(
        self,
        entity_id: int,
    ) -> bool:
        """
        Check whether an entity exists.
        """

        return self.get(entity_id) is not None