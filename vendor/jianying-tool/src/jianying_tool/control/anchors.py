"""Validate that a candidate anchor actually discriminates pages.

An anchor is only worth storing if it scores clearly higher on its own page
than on any other. That is measurable, so it is measured rather than assumed.

This exists because it was assumed, and the assumption was wrong. Four editor
anchors were added by eye; the resulting score matrix showed one of them
scoring 0.802 on the *templates* page, above the 0.80 acceptance gate, and the
existing templates search-box anchor scored 0.866 on the *editor* page. The
net effect was that no page could be identified confidently at all.

Small, low-contrast regions are the usual culprits: a dark rectangle matches
other dark rectangles. Text-bearing regions with real structure discriminate.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image

from . import matching

# A usable anchor must reach this on its own page...
MIN_OWN_SCORE = 0.90
# ...and lead the next best page by this much.
MIN_MARGIN = 0.30


@dataclass(frozen=True)
class AnchorReport:
    name: str
    page: str
    scores: dict[str, float]
    own_score: float
    runner_up: float

    @property
    def margin(self) -> float:
        return self.own_score - self.runner_up

    @property
    def ok(self) -> bool:
        return self.own_score >= MIN_OWN_SCORE and self.margin >= MIN_MARGIN

    def __str__(self) -> str:
        cells = " ".join(f"{p}={s:.3f}" for p, s in self.scores.items())
        verdict = "OK" if self.ok else "REJECT"
        return (f"{self.name}: {cells}  own={self.own_score:.3f} "
                f"margin={self.margin:+.3f}  {verdict}")


def evaluate(template: Image.Image, page_name: str,
             screens: dict[str, Image.Image]) -> AnchorReport:
    """Score one candidate anchor against a screenshot of every page."""
    scores: dict[str, float] = {}
    for name, image in screens.items():
        try:
            scores[name] = matching.find(image, template).score
        except ValueError:
            scores[name] = -1.0

    own = scores.get(page_name, -1.0)
    others = [s for n, s in scores.items() if n != page_name]
    return AnchorReport(
        name="", page=page_name, scores=scores,
        own_score=own, runner_up=max(others) if others else 0.0,
    )


def validate_library(screens: dict[str, Image.Image], library) -> list[AnchorReport]:
    """Check every anchor in the library against every page screenshot.

    Call this after recording, and in tests: an anchor that fails here will
    silently weaken page identification rather than announce itself.
    """
    reports: list[AnchorReport] = []
    for page_name in screens:
        try:
            page = library(page_name)
        except KeyError:
            continue
        for element_name, spec in page.elements.items():
            if spec.state != "anchor":
                continue
            report = evaluate(spec.load(), page_name, screens)
            reports.append(
                AnchorReport(
                    name=f"{page_name}/{element_name}",
                    page=page_name,
                    scores=report.scores,
                    own_score=report.own_score,
                    runner_up=report.runner_up,
                )
            )
    return reports
