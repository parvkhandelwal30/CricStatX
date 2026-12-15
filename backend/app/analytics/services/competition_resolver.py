from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from app.analytics.domain import (
    CompetitionRuleSet,
    IPL_T20_STRUCTURAL_RULESET,
    resolve_ruleset,
)
from app.analytics.queries import MatchScopeRow


@dataclass(slots=True, frozen=True)
class CompetitionDefinition:
    """
    Verified competition definition keyed by stable natural competition identity
    (``competition_key`` and ``league_name``) rather than database surrogate IDs.
    """

    competition_key: str
    league_name: str
    default_match_format: str | None
    rulesets: tuple[CompetitionRuleSet, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.competition_key, str)
            or not self.competition_key.strip()
        ):
            raise ValueError("competition_key must not be empty.")
        if not isinstance(self.league_name, str) or not self.league_name.strip():
            raise ValueError("league_name must not be empty.")
        if self.default_match_format is not None and (
            not isinstance(self.default_match_format, str)
            or not self.default_match_format.strip()
        ):
            raise ValueError(
                "default_match_format must not be empty when provided."
            )

        if not isinstance(self.rulesets, tuple):
            object.__setattr__(self, "rulesets", tuple(self.rulesets))
        if not self.rulesets:
            raise ValueError(
                "CompetitionDefinition must define at least one ruleset."
            )

        template_league_ids: set[int] = set()
        seen_rulesets: set[CompetitionRuleSet] = set()
        seen_version_formats: set[tuple[str, str]] = set()
        resolved_formats: set[str] = set()

        for rule in self.rulesets:
            if not isinstance(rule, CompetitionRuleSet):
                raise ValueError(
                    "All entries in CompetitionDefinition.rulesets must be "
                    "CompetitionRuleSet instances."
                )
            if rule in seen_rulesets:
                raise ValueError(
                    f"Duplicate ruleset definition '{rule.ruleset_version}' "
                    f"in competition '{self.competition_key}'."
                )
            seen_rulesets.add(rule)

            version_format_key = (
                rule.ruleset_version.strip().casefold(),
                rule.match_format.strip().upper(),
            )
            if version_format_key in seen_version_formats:
                raise ValueError(
                    f"Duplicate ruleset_version '{rule.ruleset_version}' for format "
                    f"'{rule.match_format}' in competition '{self.competition_key}'."
                )
            seen_version_formats.add(version_format_key)

            template_league_ids.add(rule.league_id)
            resolved_formats.add(rule.match_format.strip().upper())

        if len(template_league_ids) > 1:
            raise ValueError(
                f"Inconsistent ruleset template league_ids {sorted(template_league_ids)} "
                f"within competition '{self.competition_key}'."
            )

        if self.default_match_format is not None:
            normalized_default = self.default_match_format.strip().upper()
            if normalized_default not in resolved_formats:
                raise ValueError(
                    f"default_match_format '{self.default_match_format}' has no "
                    f"matching ruleset in competition '{self.competition_key}'."
                )

    @property
    def normalized_league_name(self) -> str:
        return self.league_name.strip().casefold()


@dataclass(slots=True, frozen=True)
class CompetitionResolutionResult:
    """
    Outcome of resolving natural competition identity and runtime-bound
    historical ruleset for a persisted match.
    """

    competition_key: str | None
    league_id: int
    league_name: str
    resolved_format: str | None
    ruleset: CompetitionRuleSet | None
    failure_reason: str | None = None
    warnings: tuple[str, ...] = ()


DEFAULT_COMPETITION_DEFINITIONS: tuple[CompetitionDefinition, ...] = (
    CompetitionDefinition(
        competition_key="ipl",
        league_name="Indian Premier League",
        default_match_format="T20",
        rulesets=(IPL_T20_STRUCTURAL_RULESET,),
    ),
)


class CompetitionRulesetAdapter:
    """
    Service-layer adapter resolving competition identity by natural league name
    and delegating effective-date ruleset selection to P0.1 ``resolve_ruleset``
    bound to the runtime database ``league_id``.
    """

    def __init__(
        self,
        definitions: Sequence[CompetitionDefinition] = DEFAULT_COMPETITION_DEFINITIONS,
    ) -> None:
        by_name: dict[str, CompetitionDefinition] = {}
        seen_keys: set[str] = set()
        for entry in definitions:
            if not isinstance(entry, CompetitionDefinition):
                raise ValueError(
                    "All competition definitions must be CompetitionDefinition instances."
                )
            norm_key = entry.competition_key.strip().casefold()
            norm_name = entry.normalized_league_name
            if norm_key in seen_keys:
                raise ValueError(
                    f"Duplicate competition_key '{entry.competition_key}'."
                )
            if norm_name in by_name:
                raise ValueError(
                    f"Duplicate league_name '{entry.league_name}'."
                )
            seen_keys.add(norm_key)
            by_name[norm_name] = entry
        self._by_name = by_name

    def resolve_for_match(
        self,
        match: MatchScopeRow,
        *,
        match_format: str | None = None,
    ) -> CompetitionResolutionResult:
        """
        Resolve competition and applicable immutable ruleset for ``match``.

        Fails closed for unknown competitions, missing formats, or unverified
        rulesets while propagating P0.1 overlap errors explicitly.
        """

        if match_format is not None and (
            not isinstance(match_format, str) or not match_format.strip()
        ):
            raise ValueError(
                "match_format must be a non-empty string when provided."
            )

        norm_league_name = match.league_name.strip().casefold()
        entry = self._by_name.get(norm_league_name)
        if entry is None:
            return CompetitionResolutionResult(
                competition_key=None,
                league_id=match.league_id,
                league_name=match.league_name,
                resolved_format=(
                    match_format.strip().upper()
                    if match_format is not None
                    else None
                ),
                ruleset=None,
                failure_reason="unknown_competition_identity",
            )

        warnings: list[str] = []
        if match_format is not None:
            resolved_format = match_format.strip().upper()
            if (
                entry.default_match_format is not None
                and resolved_format
                != entry.default_match_format.strip().upper()
            ):
                warnings.append("explicit_format_differs_from_competition_default")
        elif entry.default_match_format is not None:
            resolved_format = entry.default_match_format.strip().upper()
        else:
            return CompetitionResolutionResult(
                competition_key=entry.competition_key,
                league_id=match.league_id,
                league_name=match.league_name,
                resolved_format=None,
                ruleset=None,
                failure_reason="missing_match_format",
                warnings=tuple(warnings),
            )

        # Bind verified ruleset templates to the current database league_id in
        # memory only; original templates (e.g. IPL_T20_STRUCTURAL_RULESET) are
        # never mutated and all provenance/effective bounds stay identical.
        bound_rulesets = tuple(
            replace(rule, league_id=match.league_id) for rule in entry.rulesets
        )
        resolved = resolve_ruleset(
            league_id=match.league_id,
            match_format=resolved_format,
            season_year=match.season_year,
            match_date=match.match_date,
            rulesets=bound_rulesets,
        )
        if resolved is None:
            return CompetitionResolutionResult(
                competition_key=entry.competition_key,
                league_id=match.league_id,
                league_name=match.league_name,
                resolved_format=resolved_format,
                ruleset=None,
                failure_reason="no_verified_ruleset_for_format_or_date",
                warnings=tuple(warnings),
            )

        return CompetitionResolutionResult(
            competition_key=entry.competition_key,
            league_id=match.league_id,
            league_name=match.league_name,
            resolved_format=resolved_format,
            ruleset=resolved,
            failure_reason=None,
            warnings=tuple(warnings),
        )
