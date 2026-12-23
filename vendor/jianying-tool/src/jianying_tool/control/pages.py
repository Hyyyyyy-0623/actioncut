"""Decide which page Jianying is showing, from a screenshot.

The window title and the set of visible windows carry no page information —
measured, both are identical on the home page and the templates page. So page
state has to come from the pixels.

Anchors are stored in the element library (state="anchor"), captured from the
screen they were measured on. They must never be cropped from the image being
tested: that is a self-match which scores 1.0 for every page and decides
nothing.

The decision takes the argmax across candidate pages rather than testing each
against a fixed threshold. The distinction matters — off-page scores land
around 0.42-0.68 because the pages share a dark UI, so a plain "score > 0.5"
test reads the templates page as the home page. Measured margins:

    anchor              own page   other page   margin
    开始创作按钮            1.000       0.425      +0.575
    本地草稿标题            1.000       0.530      +0.470
    搜索模板框              1.000       0.678      +0.322

When no page clears the gates the answer is UNKNOWN, and callers must refuse to
act — clicking on a guess is how a tool does damage.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from PIL import Image

from . import matching
from .elements import page as load_page

# A page's best anchor must reach this on its own page...
MIN_ANCHOR_SCORE = 0.80
# ...and beat the best anchor of every other page by this much.
#
# Recalibrated from 0.30 once templates began being matched across scales.
# The scale sweep raises off-page scores too — a downscaled template matches
# generic dark regions better — so every margin compressed by roughly 0.1, and
# the home fixture fell from 0.32 to 0.25 and stopped being recognised at all.
#
# Measured across fixtures and live windows at three sizes, every correct
# identification sits between 0.25 and 0.38, while the wrong page never
# exceeds 0.75. It is the absolute gate above, not this one, that separates
# the pages; this only catches the case where two pages run close together.
MIN_MARGIN = 0.20

# What the first, hinted pass has to reach before its answer is taken without
# consulting anything else. Well above the 0.80 that merely identifies a page:
# the cheap pass is allowed to be fast only when it is also beyond doubt, and
# every anchor measured so far scores 1.000 on its own page.
CONFIDENT_ANCHOR_SCORE = 0.95

# Pages that carry anchors in the library.
#
# This tuple must cover every page that can actually be on screen. When the
# editor was missing from it, identify() confidently returned "templates" for
# an editor screenshot — the winning anchor scored 0.866 and led by 0.341, so
# both gates passed and the answer was simply wrong. A page with no anchors is
# invisible to the classifier, and the two-gate rule cannot detect that.
ANCHOR_PAGES = ("home", "templates", "editor")


class Page(str, Enum):
    HOME = "home"
    TEMPLATES = "templates"
    EDITOR = "editor"
    EXPORT_DIALOG = "export_dialog"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Verdict:
    page: Page
    scores: dict[str, float]
    best_anchor: str | None
    margin: float
    reason: str
    # Where the scores came from. A hinted pass only looks where each anchor
    # was recorded, and reports -1.0 for one it did not find there — which is
    # the right answer to the question it was asked, but not a measurement of
    # that anchor's best match anywhere in the image. Anything reading `scores`
    # rather than `page` needs to know which it has.
    from_hint: bool = False

    @property
    def confident(self) -> bool:
        return self.page is not Page.UNKNOWN


def _score(searcher: matching.Searcher, spec, *, near: bool) -> float:
    """Best score for one anchor, across its appearances and scales.

    Scaled because the whole editor re-lays-out as the window narrows: an
    anchor captured at one size scores around 0.6 at another. Variants too,
    since a control can render differently by state.

    `near` limits the search to the anchor's recorded position. That is only
    meaningful as a fast preliminary — an anchor is where it was recorded
    exactly when its own page is the one on screen, and every other page's
    anchors are somewhere else entirely.
    """
    best, _state, _tried = matching.best_of(
        searcher, spec.load_all(),
        hint=spec.hint if near else None,
        gate=matching.HINT_MIN_SCORE,
        # An anchor of a page that is not showing simply is not where it was
        # recorded, and saying so with -1.0 is the answer. Letting it fall back
        # here would do the expensive search for six of the seven anchors, and
        # the cheap pass would cost what the thorough one does.
        fallback=not near)
    return best.score if best is not None else -1.0


def _scores(searcher: matching.Searcher, pages: tuple[str, ...], *,
            near: bool) -> dict[str, float]:
    out: dict[str, float] = {}
    for page_name in pages:
        for anchor_name, spec in load_page(page_name).elements.items():
            if spec.state != "anchor":
                continue
            out[f"{page_name}/{anchor_name}"] = _score(searcher, spec, near=near)
    return out


def scores_for(image: Image.Image, pages: tuple[str, ...] = ANCHOR_PAGES, *,
               searcher: matching.Searcher | None = None) -> dict[str, float]:
    """Score every voting anchor on this image.

    One Matcher is shared across every anchor and scale. Building one per call
    was the difference between about a second and about thirty for a single
    identification, because the image FFT — the dominant cost — was being
    recomputed for each.

    Pass a Searcher in to read its hit and fallback counters afterwards; one is
    made here otherwise.

    Only elements recorded with state="anchor" get a vote. An element the
    validator rejected is demoted to state="reference" and must drop out of
    the vote — otherwise it keeps weakening the margin it failed to earn, and
    with the demoted anchors still counted, no page could clear the gate.
    """
    searcher = searcher if searcher is not None else matching.Searcher(image)
    return _scores(searcher, pages, near=False)


def confirm(image: Image.Image, expected: Page,
            pages: tuple[str, ...] = ANCHOR_PAGES, *,
            searcher: matching.Searcher | None = None) -> Verdict:
    """Assert that the screen shows `expected`, rather than asking which it is.

    An open-ended "which page is this" can only be as good as its anchor set,
    and a page missing from that set gets silently attributed to whichever
    page happens to score highest. Asking a yes/no question about a named page
    fails loudly instead.
    """
    verdict = identify(image, pages, searcher=searcher)
    if verdict.page is expected:
        return verdict
    return Verdict(
        Page.UNKNOWN, verdict.scores, verdict.best_anchor, verdict.margin,
        f"expected {expected.value} but the best match was {verdict.page.value} "
        f"({verdict.reason})",
        from_hint=verdict.from_hint,
    )


def _decide(scores: dict[str, float], *, min_anchor: float = MIN_ANCHOR_SCORE,
            min_margin: float = MIN_MARGIN, note: str = "",
            from_hint: bool = False) -> Verdict:
    """Argmax with the two gates, over whatever scores it is handed."""
    by_page: dict[str, list[tuple[str, float]]] = {}
    for key, score in scores.items():
        page_name, anchor_name = key.split("/", 1)
        by_page.setdefault(page_name, []).append((anchor_name, score))

    ranked = sorted(
        ((name, max(s for _, s in items), items) for name, items in by_page.items()),
        key=lambda row: row[1],
        reverse=True,
    )
    if not ranked:
        return Verdict(Page.UNKNOWN, scores, None, 0.0, "no anchors defined",
                       from_hint=from_hint)

    best_page, best_score, best_items = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = best_score - runner_up
    best_anchor = max(best_items, key=lambda item: item[1])[0]

    if best_score < min_anchor:
        return Verdict(
            Page.UNKNOWN, scores, best_anchor, margin,
            f"{note}best anchor scored {best_score:.3f}, below the {min_anchor:.2f} gate",
            from_hint=from_hint,
        )
    if margin < min_margin:
        return Verdict(
            Page.UNKNOWN, scores, best_anchor, margin,
            f"{note}margin over the next page is only {margin:.3f}, below {min_margin:.2f}",
            from_hint=from_hint,
        )
    return Verdict(
        Page(best_page), scores, best_anchor, margin,
        f"{note}{best_anchor} scored {best_score:.3f}, leading by {margin:.3f}",
        from_hint=from_hint,
    )


def identify(image: Image.Image, pages: tuple[str, ...] = ANCHOR_PAGES, *,
             searcher: matching.Searcher | None = None) -> Verdict:
    """Best-guess page, with the reasoning attached.

    Two passes. The first searches each anchor only where it was recorded,
    which costs about 175ms against 2.9s for the whole window; it is accepted
    only when an anchor matches there at better than 0.95, which in practice
    means the page is showing and nothing else need be consulted.

    Anything less falls through to the full vote — every anchor, over the whole
    window. That pass is what the gates in the module docstring were tuned
    against, so a screen the fast path cannot settle gets exactly the answer it
    would have got before.

    The fast pass is worth it because of where the time actually goes. Measured
    on the live editor, six of the seven anchors belong to pages that are *not*
    on screen, and an anchor whose page is not showing is by definition not at
    its recorded position — so a hint saves nothing for them and they fall
    straight back to the whole-image search. Scoring only the winner's own
    anchors first is what turns 2.9s into 175ms.
    """
    searcher = searcher if searcher is not None else matching.Searcher(image)

    quick = _decide(_scores(searcher, pages, near=True),
                    min_anchor=CONFIDENT_ANCHOR_SCORE,
                    note="near the recorded position, ", from_hint=True)
    if quick.confident:
        return quick

    return _decide(_scores(searcher, pages, near=False))
