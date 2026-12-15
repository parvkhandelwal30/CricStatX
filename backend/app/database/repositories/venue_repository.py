from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models.venue import Venue
from app.database.repositories.base_repository import BaseRepository


class VenueRepository(BaseRepository[Venue]):
    """
    Repository for Venue entities.
    """

    def __init__(
        self,
        session: Session,
    ) -> None:
        super().__init__(
            session=session,
            model=Venue,
        )

    def get_by_name(
        self,
        name: str,
    ) -> Venue | None:
        """
        Retrieve a venue by name.
        """

        with self.session.no_autoflush:
            return self.session.scalar(
                select(Venue).where(
                    Venue.name == name
                )
            )

    def exists_by_name(
        self,
        name: str,
    ) -> bool:
        """
        Check whether a venue exists.
        """

        return self.get_by_name(name) is not None

    def get_or_create(
        self,
        name: str,
        city: str | None = None,
        country: str | None = None,
    ) -> Venue:
        """
        Retrieve an existing venue or create a new one.
        """

        venue = self.get_by_name(name)

        if venue is not None:
            if city is not None and venue.city is None:
                venue.city = city

            if country is not None and venue.country is None:
                venue.country = country

            return venue

        venue = Venue(
            name=name,
            city=city,
            country=country,
        )

        self.create(venue)

        return venue