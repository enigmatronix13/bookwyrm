"""Explainable edition scoring with missing fields left neutral."""

from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz.fuzz import ratio

from .models import BookInput, EditionCandidate, normalize_text


@dataclass(frozen=True)
class Match:
    candidate: EditionCandidate
    score: float
    confidence: str
    reasons: tuple[str, ...]


def rank(request: BookInput, candidates: list[EditionCandidate]) -> list[Match]:
    matches = []
    for candidate in candidates:
        points = total = 0.0
        reasons: list[str] = []
        fields = [
            (request.isbn, candidate.isbn, 100, "ISBN"),
            (request.title, candidate.title, 40, "title"),
            (request.author, "; ".join(candidate.authors), 25, "author"),
            (
                str(request.publication_year) if request.publication_year else None,
                str(candidate.year) if candidate.year else None,
                10,
                "year",
            ),
            (request.publisher, candidate.publisher, 10, "publisher"),
            (request.language, candidate.language, 10, "language"),
            (request.edition, candidate.edition, 15, "edition"),
            (request.series, candidate.series, 5, "series"),
        ]
        for left, right, weight, label in fields:
            if not left or not right:
                continue
            total += weight
            similarity = (
                float(left == right)
                if label == "ISBN"
                else ratio(normalize_text(left), normalize_text(right)) / 100
            )
            points += weight * similarity
            if similarity >= 0.85:
                reasons.append(f"strong {label} agreement")
            elif similarity < 0.5:
                reasons.append(f"{label} conflict")
        score = round(points / total * 100, 1) if total else 0.0
        confidence = "high" if score >= 85 else "medium" if score >= 65 else "low"
        matches.append(Match(candidate, score, confidence, tuple(reasons)))
    return sorted(matches, key=lambda match: match.score, reverse=True)
