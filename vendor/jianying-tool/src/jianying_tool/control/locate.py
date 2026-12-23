"""Turn a template match into a screen point, or refuse to.

Two independent paths exist for locating a control inside the editor:

* matching, which handles the elastic parts of the layout
* anchor formulae, which are exact but only cover three regions

Matching is primary because the layout is not linear under resize. The formulae
are used as a cross-check: when both can speak and they disagree, something has
moved that the templates do not know about, and that is worth failing on.

The measured formulae, verified at three window sizes:

    sidebar element      x = constant
    right-anchored       x = width - 77
    content-centred      x = 200 + (width - 200) / 2
"""

from __future__ import annotations

from .errors import ControlError

from dataclasses import dataclass

from PIL import Image

from . import matching
from .elements import ElementSpec

# Below this a match is noise rather than a control. Measured: a genuine
# control scores ~1.0, while a wrong-page anchor still scores 0.42-0.68
# because the pages share a dark UI, so the gate has to sit well above those.
MIN_SCORE = 0.85

SIDEBAR_WIDTH = 200
RIGHT_ANCHOR_OFFSET = 77


class ElementNotFound(ControlError):
    """Raised instead of clicking on a guess."""


@dataclass(frozen=True)
class Located:
    element: str
    image_point: tuple[float, float]
    screen_point: tuple[int, int]
    score: float


def find_in_image(image: Image.Image, spec: ElementSpec, *, min_score: float = MIN_SCORE,
                  searcher: matching.Searcher | None = None) -> matching.Match:
    """Best match across every stored appearance of the element.

    Controls that render differently by state need this. The editor's 导出
    button is bright cyan while its window is active and dim teal while it is
    not, and each template scores only about 0.80 against the other — under
    the gate, so a single-template lookup reports the control as absent at
    exactly the moment it is there and clickable.

    The element's recorded position is only a starting point. The gate doubles
    as the point at which that starting point is declared a miss: a hint that
    cannot reach `min_score` is not trusted, the whole image gets searched, and
    the answer is the one this function would have given with no hint at all.
    """
    searcher = searcher if searcher is not None else matching.Searcher(image)
    # Scaled, because the toolbar re-lays-out as the window narrows and renders
    # the control smaller — an unscaled lookup measures about 0.77 on a control
    # that is plainly there.
    best, best_state, tried = matching.best_of(
        searcher, spec.load_all(), hint=spec.hint, gate=min_score)

    if best is None:
        raise ElementNotFound(
            f"{spec.page}/{spec.name}: no usable template ({'; '.join(tried)})"
        )
    if best.score < min_score:
        raise ElementNotFound(
            f"{spec.page}/{spec.name}: best score {best.score:.3f} ({best_state}) is "
            f"below the {min_score:.2f} gate — refusing to use this position. "
            f"Variants tried: {', '.join(tried)}"
        )
    return best


def locate(image: Image.Image, spec: ElementSpec, capture, *, min_score: float = MIN_SCORE) -> Located:
    """Find an element and convert to a screen point via the client origin.

    `capture` is the Capture the image came from; its client origin is what
    turns window-relative pixels into screen pixels. Using the window rect
    instead is off by 8px on a maximised frameless window, which was measured.
    """
    result = find_in_image(image, spec, min_score=min_score)
    screen = capture.to_screen(*result.center)
    return Located(spec.name, result.center, screen, result.score)


def expected_x(region: str, width: int, base_x: int | None = None) -> float:
    """The cross-check value for a layout region at a given window width."""
    if region == "sidebar":
        if base_x is None:
            raise ValueError("sidebar region needs the measured base x")
        return float(base_x)
    if region == "right_anchored":
        return float(width - RIGHT_ANCHOR_OFFSET)
    if region == "content_centred":
        return SIDEBAR_WIDTH + (width - SIDEBAR_WIDTH) / 2
    raise ValueError(f"unknown region {region!r}")


def cross_check(match: matching.Match, region: str, width: int,
                base_x: int | None = None, tolerance: float = 12.0) -> tuple[bool, str]:
    """Compare a match against the exact formula for its region.

    A disagreement means the layout moved in a way the stored templates do not
    reflect, or the match latched onto the wrong thing.
    """
    expected = expected_x(region, width, base_x)
    delta = abs(match.center_x - expected)
    if delta <= tolerance:
        return True, f"agrees with formula ({match.center_x:.0f} vs {expected:.0f})"
    return False, (
        f"match at x={match.center_x:.0f} but the {region} formula predicts "
        f"{expected:.0f} at width {width} (off by {delta:.0f}px)"
    )
